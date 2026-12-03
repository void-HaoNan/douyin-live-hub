"""Console 拆分（P7 第 4 步）的回归测试。

三件事：
1. 四个 mixin 里的每个方法都能从 Console 上拿到（MRO 接通、没丢方法）；
2. 真造一个 Console，调几个播放/开关方法，确认它们发出去的请求打到中台接口；
3. 主题/地址这类可变值走的是 console_state 那一份（改 state 能生效）。

2026-11-09 补两处：
1) 以前只在「拖滑杆」那段把 `urllib.request.urlopen` 换掉，建窗口期间 `console_layout`
   还会直连真实中台（/volume、/volume/voice、/game/profile，非启动期超时 2 秒）。
   现在建窗口之前就整体换成假 urlopen，测试不碰任何真实服务，也不再被线上中台的
   响应快慢拖着走。
2) 本文件偶发失败的真因是「数请求只看地址里有没有 /volume」：建窗口后 `_late_refresh`
   的补拉是 GET /volume，也含这几个字，正好落在计数窗口里就被算成「连拖三格发了三次」。
   现在只数「带 body 的 POST /volume」，等请求也从写死 2 秒改成「来了就走，最多 5 秒」。
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import urllib.request
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import console_mixins
import console_settings
import console_state
from lib import float_style, theme


def load_console():
    path = os.path.join(ROOT, "控制台.py")
    spec = importlib.util.spec_from_file_location("console_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["console_under_test"] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    from lib import settings as store

    failures = []
    calls = []

    def fake_post(url, *args, **kwargs):
        calls.append(("post", url))
        return {"ok": True}

    def fake_post_json(url, payload=None, *args, **kwargs):
        calls.append(("post_json", url))
        return {"ok": True}

    def fake_get(url, *args, **kwargs):
        calls.append(("get", url))
        return {}

    # 中台请求全部换成记录器，不要真打服务
    console_mixins.post = fake_post
    console_mixins.post_json = fake_post_json
    console_mixins.get_json = fake_get

    with tempfile.TemporaryDirectory() as tmp:
        store.DATA_DIR = tmp
        store.FILE = os.path.join(tmp, "settings.json")
        store._cache["mtime"] = None
        store._cache["data"] = {}

        # 建窗口期间 layout/mixin 里还有直连 urlopen 的地方，一并换掉；
        # 只记「开始拖滑杆之后」的请求，建窗口时的读取不算进去。
        raw_calls = []
        sent_bodies = []
        trace = []
        record = {"on": False}
        real_urlopen = urllib.request.urlopen

        def fake_urlopen(request, *args, **kwargs):
            url = getattr(request, "full_url", str(request))
            method = request.get_method() if hasattr(request, "get_method") else "GET"
            if record["on"]:
                raw_calls.append((method, url))
                data = getattr(request, "data", None)
                body = None
                if data:
                    try:
                        body = json.loads(data.decode("utf-8", "ignore"))
                        sent_bodies.append(body)
                    except (TypeError, ValueError):
                        pass
                trace.append((round(time.perf_counter(), 3), method, url.rsplit("/", 1)[-1], body))
            return io.BytesIO(b'{"volume": 0.4}')

        urllib.request.urlopen = fake_urlopen
        old_theme_file, old_tokens_file = theme.FILE, theme.TOKENS_FILE
        old_state_theme_file = console_state.THEME_FILE
        old_pin_file = console_state.PIN_FILE
        old_float_file = float_style.FILE
        try:
            theme.FILE = os.path.join(tmp, "theme.json")
            theme.TOKENS_FILE = os.path.join(tmp, "theme_tokens.json")
            console_state.THEME_FILE = theme.FILE
            console_state.PIN_FILE = os.path.join(tmp, "window_pin.json")
            float_style.FILE = os.path.join(tmp, "float_style.json")
            theme.invalidate()
            # 合法 card_alpha=0（全透明卡片）不能在模块顶部被 `or 255` 吞掉。
            with open(theme.FILE, "w", encoding="utf-8") as handle:
                json.dump({"appearance": "light", "accent": "#39c5bb",
                           "card_alpha": 0}, handle)
            module = load_console()
            module.get_json = lambda *args, **kwargs: {}
            module.service_running = lambda *args, **kwargs: False
            if module.CARD_ALPHA != 0:
                failures.append(f"合法 card_alpha=0 被吞成 {module.CARD_ALPHA}")
            if console_state.CARD_ALPHA != 0:
                failures.append(f"共享状态吞掉了 card_alpha=0：{console_state.CARD_ALPHA}")
            # 后面的布局/主题检查按不透明卡片走，避免 0 透明度影响像素断言。
            module.CARD_ALPHA = 255
            console_state.CARD_ALPHA = 255
            app = QApplication.instance() or QApplication([])
            with mock.patch.object(module.Console, "_restore_floats", lambda self: None):
                window = module.Console()
            if hasattr(window, "timer"):
                window.timer.stop()   # 避免触发与本轮主题/样式无关的 _tick 轮询
            for name in ("_float_watch", "_theme_watch"):
                watch = getattr(window, name, None)
                if watch is not None:
                    watch.stop()
            window.apply_theme({"card_alpha": 255})

            # 空 song 分支必须真实走一遍：局部播放状态文本不能遮蔽 state 模块。
            window._stamp_checked = True
            window._now = {}
            window._progress_cache = {}
            window._lyrics, window._trans = [], []
            window._ambient_ticks = 0
            window._service_cache = None
            try:
                window._tick()
            except Exception as error:  # noqa: BLE001 - 测试要报出具体崩溃
                failures.append(f"_tick 空歌分支崩溃：{type(error).__name__}: {error}")
            else:
                faint = console_state.tokens()["faint"].lower()
                if window.song.text() != "没有在放歌":
                    failures.append(f"空歌分支没有显示空态：{window.song.text()!r}")
                if faint not in window.lyric.toHtml().lower():
                    failures.append("空歌分支的歌词占位没有使用 faint 令牌")

            # 1) 每个 mixin 方法都挂在 Console 上
            for mixin_name in ("PlaybackMixin", "FloatMixin", "SettingsMixin", "PlatformMixin"):
                mixin = getattr(console_mixins, mixin_name)
                own = [n for n, v in vars(mixin).items() if callable(v) and not n.startswith("__")]
                missing = [n for n in own if not hasattr(module.Console, n)]
                if missing:
                    failures.append(f"{mixin_name} 的方法没接到 Console 上：{missing[:6]}")
                print(f"  {mixin_name}: {len(own)} 个方法都在 Console 上" if not missing else "")

            # 2) 真调几个方法，看请求有没有发出去
            # set_volume 走的是 urllib.request 直连（在子线程里），上面那份假 urlopen 就能看到。
            # 2026-11-09 起它带 250ms 防抖：拖一格的中间值不再各发一个请求，
            # 所以要推 Qt 事件循环等定时器到点，而且连拖三格只该发一次。

            def volume_posts():
                """只数「带 body 的 POST /volume」——建窗口后的补拉是 GET /volume，
                也含 /volume 字样，混进来就会误报成「发了三次」（本文件偶发失败的真因）。"""
                return [url for method, url in raw_calls
                        if method == "POST" and url.rstrip("/").endswith("/volume")]

            def pump_until(predicate, seconds):
                end = time.perf_counter() + seconds
                while not predicate() and time.perf_counter() < end:
                    app.processEvents()
                    time.sleep(0.01)

            record["on"] = True
            window.set_volume(20)
            window.set_volume(30)
            window.set_volume(40)
            pump_until(lambda: bool(volume_posts()), 5.0)
            pump_until(lambda: False, 0.6)   # 再放一会儿，确认「连拖三格」没有变成三次请求

            volume_calls = volume_posts()
            if not volume_calls:
                failures.append(f"set_volume 没发出 /volume 请求，实际：{raw_calls}")
            elif len(volume_calls) > 1:
                failures.append(f"连拖三格应该只发一次 /volume，实际发了 {len(volume_calls)} 次，"
                                f"body：{sent_bodies}，trace：{trace}")
            if not sent_bodies:
                failures.append("set_volume 的请求没带 body")
            elif abs(float(sent_bodies[0].get("value", -1)) - 0.4) > 0.001:
                failures.append(f"防抖应该只发最后一次（0.4），实际：{sent_bodies[0]}")

            cases = [
                ("toggle_pause", (), ("/pause", "/resume")),
                ("next_song", (), ("/next",)),
            ]
            for name, args, expect in cases:
                before = len(calls)
                try:
                    getattr(window, name)(*args)
                except Exception as error:  # noqa: BLE001
                    failures.append(f"{name} 调用失败：{error}")
                    continue
                made = [url for _kind, url in calls[before:]]
                if not any(any(token in url for token in expect) for url in made):
                    failures.append(f"{name} 没发出预期请求，实际：{made}")

            # 3) 地址读的是 console_state 那一份
            console_mixins.state.QUEUE = "http://127.0.0.1:65001"
            before = len(calls)
            window.next_song()
            made = [url for _kind, url in calls[before:]]
            if not any("65001" in url for url in made):
                failures.append(f"改 console_state.QUEUE 没生效，实际请求：{made}")

            # 3.4) 面板选屏必须真的发 /screen/target
            # 2026-11-13 真事故：这里写的是裸 `QUEUE`，模块里只有 `state.QUEUE`，
            # NameError 被 except 吞成「切换识别屏幕失败」，用户点了没反应。
            class _FakeCombo:
                def currentData(self):
                    return "2"

            keep_pick = getattr(window, "screen_pick", None)
            keep_vision = getattr(window, "screen_vision", None)
            window.screen_pick = _FakeCombo()
            window.screen_vision = None
            before = len(calls)
            try:
                window._on_screen_pick(0)
            except Exception as error:  # noqa: BLE001 - 测的就是它不该抛
                failures.append(f"_on_screen_pick 抛异常：{error}")
            made = [url for _kind, url in calls[before:]]
            if not any(url.rstrip("/").endswith("/screen/target") for url in made):
                failures.append(
                    f"面板选屏没发 /screen/target（状态栏：{window.status.text()!r}，请求：{made}）")
            elif any("失败" in window.status.text() for _ in (0,)):
                failures.append(f"面板选屏报失败：{window.status.text()!r}")
            window.screen_pick = keep_pick
            window.screen_vision = keep_vision

            # 3.5) 切平台要同步到控制台两栏 + 悬浮窗            # 以前读的是 chat_mic_view / chat_live_view 两个不存在的属性，等于从没生效过
            got = []

            class _FakeView:
                def set_platform(self, platform):
                    got.append(platform)

            window.chat_views = {"mic": _FakeView(), "live": _FakeView()}
            window._chat_windows = {"mic": _FakeView(), "live": None}
            window._live_platform = "bilibili"
            window._live_mode = "both"
            window._sync_chat_platform()
            if got != ["bilibili", "bilibili", "bilibili"]:
                failures.append(f"切平台没同步到三个视图（两栏 + 悬浮窗）：{got}")

            class _ClosableView:
                def __init__(self):
                    self.closed = False

                def close(self):
                    self.closed = True

            floating = _ClosableView()
            window._chat_windows = {"mic": floating, "live": None}
            window._player_float_proc = None
            window._float_pid_file = lambda: os.path.join(ROOT, "tests", "missing-float-pid.json")
            window._pid_alive = lambda _pid: False
            window._close_all_floats()
            if not floating.closed:
                failures.append("退出时没有关闭实际保存的对话悬浮窗")

            from lib import llm_pick

            real_stt_conn = llm_pick.stt_conn
            real_get = console_mixins.settings.get
            llm_pick.stt_conn = lambda provider="": {"id": provider, "model": "当前识别模型"}
            console_mixins.settings.get = lambda key, default=None: {
                "voice.asr_vendor": "", "voice.asr_service": "current-stt"}.get(key, default)
            try:
                note = window._asr_route_note("mic")
                if "当前识别模型" not in note:
                    failures.append(f"跟随 AstrBot 的识别说明没有显示当前选择：{note}")
            finally:
                llm_pick.stt_conn = real_stt_conn
                console_mixins.settings.get = real_get

            # 3.6) 电脑声音路由说明必须读真实矩阵：讯飞 RTASR 已接入，不能再写死「未接入」
            values = {
                "desktop.asr_vendor": "xunfei",
                "desktop.asr_service": "xf_rtasr_llm",
                "voice.asr_vendor": "",
                "voice.asr_mode": "stream",
                "voice.asr_service": "auto",
            }
            real_get = console_mixins.settings.get
            console_mixins.settings.get = lambda key, default=None: values.get(key, default)
            try:
                note = window._asr_route_note("desktop")
                if "实时语音转写大模型" not in note:
                    failures.append(f"电脑声音路由说明没有使用真实矩阵：{note!r}")
                if "未接入" in note:
                    failures.append(f"电脑声音路由说明仍是死代码：{note!r}")
                if "由服务端自动断句" not in note:
                    failures.append(f"电脑声音路由说明没有真实断句信息：{note!r}")
            finally:
                console_mixins.settings.get = real_get

            # 设置保存后，主面板和自动/手动频率必须同步到同一实际值。
            real_pet_sync = console_mixins.sync_pet_speech_gap
            pet_calls = []
            console_mixins.sync_pet_speech_gap = lambda *args: (pet_calls.append(args) or [])
            store.update_many({"chat.frequency": "normal", "voice.context_profile": "balanced",
                               "chat.min_gap": 45, "chat.recall": True,
                               "chat.auto_frequency": False,
                               "voice.reply": False, "mic.reply_all": False})
            window.chat_frequency.blockSignals(True)
            window.chat_frequency.setCurrentIndex(window.chat_frequency.findData("quiet"))
            window.chat_frequency.blockSignals(False)
            window.reply_voice.setChecked(True)
            window.mic_reply_all.setChecked(True)
            try:
                window._sync_frequency_lock(force=True)
                if window.chat_frequency.currentData() != "normal":
                    failures.append("设置里的手动频率没有同步到主面板")
                if "实际间隔 45 秒" not in window.status.text():
                    failures.append(f"主面板没有显示最终主动间隔：{window.status.text()!r}")
                if not hasattr(window, "_sync_panel_controls"):
                    failures.append("缺少保存后同步主面板开关的入口")
                else:
                    window._sync_panel_controls()
                    if window.reply_voice.isChecked() or window.mic_reply_all.isChecked():
                        failures.append("主面板仍显示旧的开关状态")
                store.update_many({"chat.auto_frequency": True, "chat.min_gap": 50})
                with mock.patch("lib.speech_pace.auto_level", return_value="chatty"):
                    window._sync_frequency_lock(force=True)
                if window.chat_frequency.currentData() != "chatty" or window.chat_frequency.isEnabled():
                    failures.append("自动调频没有显示实际档位并禁用手动选择")
                if "自动" not in window.status.text() or "实际间隔 30 秒" not in window.status.text():
                    failures.append(f"自动调频没有显示统一计算后的实际间隔：{window.status.text()!r}")

                # 关闭主动发言后，状态栏不得继续显示一个“已生效”的主动间隔。
                store.update_many({"chat.auto_frequency": False, "chat.recall": False,
                                   "chat.min_gap": 45, "voice.context_profile": "balanced",
                                   "chat.frequency": "normal"})
                window._speech_gap_applied = 45
                pet_calls.clear()
                window._sync_frequency_lock(force=True)
                if "已关闭" not in window.status.text() or "主动间隔" in window.status.text():
                    failures.append(f"关闭后仍显示主动间隔：{window.status.text()!r}")
                if (3600, 3600) not in [(float(a), float(b)) for a, b in pet_calls]:
                    failures.append(f"关闭后没有暂停桌宠自主说话：{pet_calls}")

                # 面板开关本身也要走既有真实控制方法，而不是只改显示。
                store.set("chat.recall", True)
                store.set("chat.min_gap", 45)
                pet_calls.clear()
                window._speech_gap_applied = 45
                window.set_chat_recall(False)
                if store.get("chat.recall") is not False:
                    failures.append("面板关闭主动发言没有落盘")
                if "主动发言" not in window.status.text() or "主动间隔" in window.status.text():
                    failures.append(f"面板关闭后状态栏仍显示主动间隔：{window.status.text()!r}")
                if (3600, 3600) not in [(float(a), float(b)) for a, b in pet_calls]:
                    failures.append(f"面板关闭没有调用真实桌宠间隔控制：{pet_calls}")
                window.set_chat_recall(True)
                if not hasattr(window, "_snapshot_now"):
                    failures.append("缺少把真实播放快照转换为界面状态的统一入口")
                else:
                    view = window._snapshot_now({"state": {"current": {"song": "准备中"}, "paused": False},
                                                   "now": {}, "player": {"playing": False, "paused": False}})
                    if view["playing"]:
                        failures.append("准备中但没有播放器时被界面标成播放中")
                    view = window._snapshot_now({"state": {"current": {"song": "待恢复"}, "paused": True},
                                                   "now": {}, "player": {"playing": False, "paused": True}})
                    if view["playing"] or not view["paused"]:
                        failures.append("待恢复歌曲没有显示为暂停")
            finally:
                console_mixins.sync_pet_speech_gap = real_pet_sync

            # 启动时状态栏还没建好，也必须在建好后按统一结果显示实际档位。
            store.update_many({"chat.auto_frequency": True, "chat.min_gap": 50,
                               "chat.recall": True, "voice.context_profile": "balanced"})
            with (mock.patch("lib.speech_pace.auto_level", return_value="chatty"),
                  mock.patch.object(module.Console, "_restore_floats", lambda self: None)):
                startup = module.Console()
            if startup.chat_frequency.currentData() != "chatty" or startup.chat_frequency.isEnabled():
                failures.append("启动时没有显示自动调频的实际档位")
            if "自动" not in startup.status.text() or "实际间隔 30 秒" not in startup.status.text():
                failures.append(f"启动时状态栏没有显示主动发言实际值：{startup.status.text()!r}")
            startup.deleteLater()
            store.update_many({"chat.auto_frequency": False})

            # 4) 点标题栏余额会置刷新标记，下一拍轮询立即拉用量
            if getattr(window, "_usage_want_refresh", None) is not False:
                failures.append("用量刷新标记初始应为 False")
            window.titlebar.balance.clicked.emit()
            if window._usage_want_refresh is not True:
                failures.append("点标题栏余额没置上刷新标记")
            if "刷新余额" not in window.status.text():
                failures.append(f"点完状态栏没提示，实际：{window.status.text()!r}")

            # 5) 底栏今日花费可点，点开记账明细（这里只验接线，不真的 exec 模态框）
            if not hasattr(window.spend, "clicked"):
                failures.append("底栏花费标签不是可点的 ClickLabel")
            if not callable(getattr(window, "open_usage_dialog", None)):
                failures.append("缺 open_usage_dialog 方法")

            # 6) 两个识别下拉共用同一套未接入/仅整段文案
            voice_tencent = dict(window._asr_service_choices("tencent", "stream"))
            voice_xunfei = dict(window._asr_service_choices("xunfei", "stream"))
            desktop_xunfei = dict(window._desktop_service_choices("xunfei"))
            for key in ("tx_stream_2", "tx_stream_1", "tx_stream_generic"):
                if "未接入" in voice_tencent.get(key, ""):
                    failures.append(f"腾讯已接入服务被标未接入：{key}={voice_tencent.get(key)!r}")
            if "未接入" not in voice_xunfei.get("xf_iat_llm_2", ""):
                failures.append("讯飞未接入服务没有未接入标签")
            if "仅整段" in voice_xunfei.get("xf_iat_classic", ""):
                failures.append("麦克风里的 classic 不应标仅整段")
            if "仅整段" not in desktop_xunfei.get("xf_iat_classic", ""):
                failures.append("电脑声音 xf_iat_classic 没有仅整段说明")
            if "未接入" not in desktop_xunfei.get("xf_iat_llm_2", ""):
                failures.append("电脑声音未接入服务没有未接入标签")
            voice_auth = dict(window._asr_service_choices(
                "tencent", "stream", authorization={"tx_stream_1": "额度不足"}))
            if "（额度不足）" not in voice_auth.get("tx_stream_1", ""):
                failures.append("控制台服务标题没有复用账号状态文案")
            desktop_auth = dict(window._desktop_service_choices(
                "xunfei", authorization={"xf_rtasr_llm": "协议不支持"}))
            if "（协议不支持）" not in desktop_auth.get("xf_rtasr_llm", ""):
                failures.append("电脑声音服务标题没有复用账号状态文案")

            # 7) 设置保存后刷新主面板唱歌费用，不要求重开窗口
            store.set("song.cost", 77)
            store.set("song.require_gift", True)
            window._sync_panel_controls()
            if getattr(window, "live_cost_stepper", None) is None:
                failures.append("主面板缺少唱歌费用 Stepper")
            elif (window.live_cost_stepper.value != 77
                  or window.cost_label.text() != "77"):
                failures.append(
                    f"设置保存后主面板唱歌费用没刷新：{window.live_cost_stepper.value} / "
                    f"{window.cost_label.text()!r}")

            # 8) M7 主题：切色后标题栏/菜单/提示/字体都还在，hover 不再固定蓝
            theme.update({"accent": "#39c5bb", "appearance": "light", "chat_font": 18,
                          "personal_note": "别丢"})
            pin_before = window.titlebar.pin_btn.icon().cacheKey()
            window.apply_theme({"accent": "#39c5bb", "appearance": "dark",
                                "bg_image": "", "chat_font": 19})
            themed = window.styleSheet()
            for needle in ("QMenu", "QToolTip", "QPushButton#windowPin",
                           "font-family", "QPushButton#primary",
                           "QScrollBar::handle", "QListWidget::item:selected",
                           "QPushButton:disabled"):
                if needle not in themed:
                    failures.append(f"换主题后主窗样式丢了 {needle!r}")
            if "#0056b3" in themed:
                failures.append("换主题后仍保留写死的蓝色 hover")
            # 8.1) 主窗 Stepper 必须复用 dialog_qss 的输入框/加减按钮样式（真实 Qt 像素）
            stepper = getattr(window, "live_cost_stepper", None)
            if not isinstance(stepper, console_settings.Stepper):
                failures.append("主面板唱歌费用没有复用共享 Stepper")
            else:
                for widget in getattr(window, "_cost_widgets", ()):
                    widget.setEnabled(True)
                window.show()
                app.processEvents()
                tokens = console_state.tokens()

                def color_pixels(widget, color):
                    image = widget.grab().toImage()
                    target = str(color).lower()
                    return sum(
                        1
                        for x in range(image.width())
                        for y in range(image.height())
                        if image.pixelColor(x, y).name().lower() == target
                    )

                if color_pixels(stepper.value_edit, tokens["input"]) < 50:
                    failures.append("主窗 Stepper 数值框没有应用 QLineEdit 输入框样式")
                if color_pixels(stepper.plus, tokens["button"]) < 50:
                    failures.append("主窗 Stepper 加减按钮没有应用 #stepperButton 样式")
                if (stepper.unit_label is None
                        or not (stepper.value_edit.geometry().right() < stepper.plus.x()
                                < stepper.unit_label.x())):
                    failures.append("主窗 Stepper 顺序被样式改动：应为 数值 < 加 < 单位")
            if window.titlebar.pin_btn.icon().cacheKey() == pin_before:
                failures.append("标题栏图标没有跟随主题重刷")
            if console_state.ACCENT != "#39c5bb" or console_state.APPEARANCE != "dark":
                failures.append(
                    f"主窗主题状态没同步：{console_state.ACCENT} / {console_state.APPEARANCE}")
            if console_state.CHAT_FONT != 19:
                failures.append(f"主窗字号没同步：{console_state.CHAT_FONT}")
            dark_data = theme.values()
            if dark_data.get("personal_note") != "别丢":
                failures.append(f"apply_theme 覆盖了未知键：{dark_data}")
            if "QWidget { background: #f5f5f7" in themed:
                failures.append("暗色外观仍使用亮色窗口底")
            with mock.patch("lib.theme.read_system_dark", return_value=True):
                window.apply_theme({"appearance": "system"})
                if console_state.RESOLVED != "dark":
                    failures.append(
                        f"跟随系统没有解析成深色：{console_state.RESOLVED}")
                if "#171719" not in window.styleSheet():
                    failures.append("跟随系统深色时主窗没有换成暗色令牌")
            # 主题文件在别处变化（模式/字体/背景）时，轮询要能整体跟上
            before = window.styleSheet()
            theme.update({"appearance": "light", "chat_font": 21,
                          "bg_image": os.path.join(ROOT, "assets", "cover_placeholder.png")})
            window._watch_theme_file()
            with open(theme.FILE, encoding="utf-8-sig") as handle:
                saved_theme = json.load(handle)
            derived_colors = set(theme.palette("light", "#39c5bb")) - {"accent"}
            leaked = sorted(derived_colors & set(saved_theme))
            if leaked:
                failures.append(f"系统跟随保存把派生色写回 theme.json：{leaked}")
            if console_state.APPEARANCE != "light" or console_state.CHAT_FONT != 21:
                failures.append(
                    f"主题监视只认强调色，没跟上模式/字体："
                    f"{console_state.APPEARANCE} / {console_state.CHAT_FONT}")
            if not console_state.BG_IMAGE.endswith("cover_placeholder.png"):
                failures.append(f"主题监视没跟上背景图：{console_state.BG_IMAGE}")
            if window.styleSheet() == before:
                failures.append("主题监视改了模式/字体但没有重刷主窗样式")
            theme.update({"accent": "#39c5bb", "appearance": "light", "chat_font": 18,
                          "bg_image": ""})
        finally:
            urllib.request.urlopen = real_urlopen
            theme.FILE = old_theme_file
            theme.TOKENS_FILE = old_tokens_file
            console_state.THEME_FILE = old_state_theme_file
            console_state.PIN_FILE = old_pin_file
            float_style.FILE = old_float_file
            theme.invalidate()

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS Console 拆分：4 组方法都接通，播放/切歌/音量真的发出请求，地址读共享状态，"
          "card_alpha=0、空歌 _tick 与主窗 Stepper 样式通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
