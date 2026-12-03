"""Console 的几个功能分组：播放、悬浮窗、开关设置、直播平台。

P7 拆分产物（第 4 步）：这些方法原来都在 `控制台.Console` 里（一个类 105 个方法）。
只搬位置，逻辑和 `self` 状态都没动；Console 现在继承这四个 mixin，
MRO 上它们的方法和原来一样能访问 self 的全部属性。

方法体里读的中台地址/主题色走 `console_state`（都改成 `state.XXX`），
因为那些值在运行时会被改（换主题、改 hub 地址），必须读共享的那一份。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

from PySide6.QtCore import QPropertyAnimation, QSize, QTimer
from PySide6.QtGui import (
    QGuiApplication,
    QPixmap,
)
from PySide6.QtWidgets import (
    QDialog,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QWidget,
)

import console_state as state
from console_dialogs import CookieDialog, PlaylistDialog, SongsDialog
from console_helpers import (
    SERVICES,
    get_json,
    load_chat_recall,
    load_desktop_enabled,
    load_mic_enabled,
    load_reply_voice,
    log_action,
    post,
    post_json,
    save_chat_frequency,
    save_chat_recall,
    save_mic_enabled,
    save_reply_voice,
    sync_pet_speech_gap,
)
from console_icons import bilibili_icon, douyin_icon
from console_settings import proactive_status_text, proactive_values
from console_state import (
    HERE,
    LIVE_PLATFORM_LABELS,
    LIVE_SETTING_KEYS,
    LIVE_TOGGLE_LABELS,
    save_theme,
    save_window_pos,
    service_running,
)
from console_widgets import CoverBadge
from lib import settings
from logger import get_logger
from 对话面板 import ChatWindow

log = get_logger("console")

#: 余额低于这个数就标红（2026-11-12 用户定：写死，不再做成设置项）
LOW_BALANCE = 10.0

# 封面旋转角度：_spin_cover 设、_apply_cover_now 读，两个方法都在本模块
COVER_ANGLE = 0.0


class PlaybackMixin:
    """播放/封面/歌词（P7 拆出来的方法组）。"""

    def _apply_cover_now(self) -> None:
        """主线程里把已取到的封面贴上去（方形/唱片两种样式都走 lib/cover）。

        图片必须属于当前任务：切歌后旧任务的迟到信号到了，也不能贴图或写缓存。
        """
        image = getattr(self, "_cover_image", None)
        if image is not None and not image.isNull():
            task = str(getattr(self, "_cover_image_task", "") or "")
            current = str(getattr(self, "_cover_key", "") or "")
            if task and (not current or task != current):
                # 迟到回包：清掉待贴图，保留当前正在显示的上一张，不回写缓存。
                self._cover_image = None
                self._cover_image_task = ""
            else:
                self._cover_source = QPixmap.fromImage(image)   # 只在这里转 QPixmap
                self._cover_image = None
                self._cover_image_task = ""
                # 开了「跟随封面换色」就顺手把主题色也换掉（图还没被清掉时算）
                self._apply_cover_theme(image)
                # 按任务键缓存：同一首歌重新排队会换 queue_item_id，不能复用上一任务。
                key = task or current
                if key:
                    cache = getattr(self, "_cover_cache", None)
                    if not isinstance(cache, dict):
                        cache = self._cover_cache = {}
                    cache[key] = self._cover_source
                    if len(cache) > 60:      # 只留最近 60 张，别无限涨
                        for old in list(cache)[:-60]:
                            cache.pop(old, None)
                self._cover_task = key
        src = getattr(self, "_cover_source", None)
        if src is None or src.isNull():
            return
        self.cover.setStyleSheet("background:transparent; border:none;")
        self.cover.setPixmap(self._rounded_cover(src, COVER_ANGLE if state.COVER_MODE == "vinyl" else 0.0))


    def _tick_lyric(self):
        if not self._lyrics:
            return
        elapsed = float(getattr(self, "_elapsed", 0.0)) + float(self._now.get("offset") or 0)
        # 取行逻辑统一在 lib/lyric.py：悬浮窗用的是同一个函数，两边不会再有差别
        try:
            from lib.lyric import pair as _lyric_pair
        except Exception:
            _lyric_pair = None
        if _lyric_pair is not None:
            current, translated, _stamp = _lyric_pair(self._lyrics, self._trans, elapsed)
        else:
            current, translated = "", ""
        # 双语两行都用主题色：以前靠 QSS 的 QLabel#lyric 上色，换主题后一旦
        # 有地方把行内样式清掉就退回默认色；这里直接写进富文本，跟着 state.ACCENT 走。
        self._set_lyric(current, translated, elapsed)


    def _set_lyric(self, current: str, translated: str, elapsed: float) -> None:
        """三行窗口：上一句灰、当前句主题色、下一句灰；自动滚到当前句。"""
        import html as _html

        lines = getattr(self, "_lyrics", []) or []
        index = -1
        for i, item in enumerate(lines):
            _text, start = self._line_of(item)
            if start <= elapsed:
                index = i
            else:
                break
        prev_text = ""
        next_text = ""
        if 0 <= index - 1 < len(lines):
            prev_text = self._line_of(lines[index - 1])[0]
        if 0 <= index + 1 < len(lines):
            next_text = self._line_of(lines[index + 1])[0]

        color = state.tokens()["accent_text"]
        dim = state.tokens()["faint"]
        body = []
        if prev_text:
            body.append('<p align="center" style="margin:0;color:%s;font-size:11pt;">%s</p>'
                        % (dim, _html.escape(prev_text)))
        if current and translated and translated != current:
            body.append('<p id="cur" align="center" style="margin:0;color:%s;font-size:12pt;">%s<br>%s</p>'
                        % (color, _html.escape(current), _html.escape(translated)))
        elif current:
            body.append('<p id="cur" align="center" style="margin:0;color:%s;font-size:12pt;">%s</p>'
                        % (color, _html.escape(current)))
        else:
            body.append('<p id="cur" align="center" style="margin:0;color:%s;font-size:12pt;">（这一句还没开始）</p>'
                        % color)
        if next_text:
            body.append('<p align="center" style="margin:0;color:%s;font-size:11pt;">%s</p>'
                        % (dim, _html.escape(next_text)))
        self.lyric.setHtml("".join(body))
        self.lyric.scrollToAnchor("cur")


    def _history(self):
        data = get_json(state.QUEUE + "/history")
        return data.get("items") or []


    def play_history(self, step):
        """上一首：交给中台的 /history/prev（它自己从历史里挑、停当前、开唱）。

        以前是「先跳过再回放」，跳过会让背景歌单补一首新的，两边抢播放，
        最后常常变成当前歌被清空、音乐停掉（2026-11-08 验收发现）。
        """
        if step >= 0:
            return  # 目前只有「上一首」用这个方法
        self._set_status("上一首…")

        def work():
            return post_json(state.QUEUE + "/history/prev", {})

        def done(result, error):
            info = result or {}
            if error is not None or isinstance(result, Exception) or not info.get("ok"):
                reason = str((result if isinstance(result, Exception) else None)
                             or (info.get("error") if isinstance(info, dict) else None)
                             or error or "未知原因")[:40]
                self._set_status(f"上一首失败：{reason}")
                log.warning("[上一首] 失败：%s", reason)
                return
            # 接口是异步的：真正切歌在后台解析音源，界面等状态刷新即可
            self._set_status("上一首：正在切（解析音源约几秒）")

        self._run_bg(work, done)


    def _cover_click_pause(self):
        """单击封面：暂停/继续。和双击共用同一个点击序列，所以要能单独取消。

        中央那个大图标要按「切完之后」的状态画：刚把歌暂停就显示 ▶（可以播），
        刚继续就显示 ⏸。以前用的是 self._now，它一秒才刷新一次，点完还是旧状态，
        所以图标正好反着来。
        """
        was_playing = bool(self._now.get("playing"))
        self.toggle_pause()
        self._flash_cover_state("▶" if was_playing else "⏸")


    def _flash_cover_state(self, glyph: str):
        """在封面中央浮一个播放/暂停提示：淡入、停半秒、再淡出。"""
        if not hasattr(self, "_cover_overlay"):
            badge = CoverBadge(self.cover)
            effect = QGraphicsOpacityEffect(badge)
            badge.setGraphicsEffect(effect)
            self._cover_overlay = badge
        badge = self._cover_overlay
        badge.set_paused(glyph != "▶")
        badge.move((self.cover.width() - badge.width()) // 2,
                   (self.cover.height() - badge.height()) // 2)
        badge.show()
        badge.raise_()
        effect = badge.graphicsEffect()
        effect.setOpacity(0.0)
        anim = QPropertyAnimation(effect, b"opacity", self)
        anim.setDuration(140)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.finished.connect(lambda: QTimer.singleShot(520, self._fade_cover_out))
        anim.start(QPropertyAnimation.DeleteWhenStopped)
        self._cover_anim = anim


    def _fade_cover_out(self) -> None:
        badge = getattr(self, "_cover_overlay", None)
        if badge is None:
            return
        effect = badge.graphicsEffect()
        anim = QPropertyAnimation(effect, b"opacity", self)
        anim.setDuration(420)
        anim.setStartValue(effect.opacity())
        anim.setEndValue(0.0)
        anim.finished.connect(badge.hide)
        anim.start(QPropertyAnimation.DeleteWhenStopped)
        self._cover_anim = anim


    def prev_song(self):
        self.play_history(-1)


    def toggle_pause(self):
        action = "pause" if self._now.get("playing") else "resume"
        self._set_status("已暂停" if action == "pause" else "继续播放")

        def work():
            post(state.QUEUE + "/" + action)
            post(state.MEDIA + ("/pause" if action == "pause" else "/resume"))

        self._run_bg(work)


    def next_song(self):
        self._set_status("下一首")

        def work():
            post(state.QUEUE + "/skip")
            post(state.MEDIA + "/next")

        self._run_bg(work)


    def set_voice_volume(self, value):
        """语音音量：请求走后台，失败回主线程写状态栏。

        旧写法在 except 里用 lambda 捕获 error，Python 出 except 就会删掉这个名字，
        回调真正执行时必然 NameError（等于失败被吞）。
        """
        def call():
            post_json(state.QUEUE + "/volume/voice", {"value": max(0.0, min(1.0, value / 100))})

        def done(_result, error):
            if error is not None:
                self._set_status(f"语音音量保存失败：{error}")

        self._run_bg(call, done)


    def set_volume(self, value):
        """拖动滑杆：250ms 防抖，拖动过程中只发最后一次。

        以前每个 valueChanged 就起一个线程发 POST /volume，拖一格滑杆几十个请求；
        中台处理一次 /volume 要全进程扫音量会话（见性能报告 P1-6），全是白干。
        回包里的实际音量写进 _vol_pending，避免和响度增益互相抢。
        """
        self._vol_target = int(value)
        timer = getattr(self, "_vol_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(250)
            timer.timeout.connect(self._flush_volume)
            self._vol_timer = timer
        timer.start()

    def _flush_volume(self):
        """防抖到点后发一次；上一次还没回就只记「还要再发」，回包后立刻补最后一次。"""
        target = getattr(self, "_vol_target", None)
        if target is None:
            return
        if getattr(self, "_vol_inflight", False):
            self._vol_again = True
            return
        self._vol_inflight = True
        self._vol_again = False

        def call():
            request = urllib.request.Request(
                state.QUEUE + "/volume",
                data=json.dumps({"value": target / 100}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            return json.loads(urllib.request.urlopen(request, timeout=3)
                              .read().decode("utf-8", "ignore"))

        def done(result, error):
            self._vol_inflight = False
            if error is None and isinstance(result, dict):
                try:
                    self._vol_pending = float(result.get("volume") or 0.0)
                except (TypeError, ValueError):
                    pass
            elif error is not None:
                log.info("音量设置没送到中台：%s", str(error)[:60])
            if getattr(self, "_vol_again", False):
                self._vol_again = False
                self._flush_volume()

        self._run_bg(call, done)


    def _sync_volume_slider(self):
        """滑块只代表用户设定的基础音量；响度增益不写回滑块，免得拖着被拉回。"""
        return


    def _on_game_mode(self, _index):
        """切游戏模式：中台按新配置换 ROI 和解说提示词，下一帧就生效。"""
        pid = str(self.game_mode.currentData() or "none")
        label = self.game_mode.currentText()
        self._set_status("游戏模式：正在切换…")

        def call():
            return post_json(state.QUEUE + "/game/profile", {"id": pid})

        def done(result, error):
            if error is not None:
                self._set_status("游戏模式切换失败：%s" % error)
                log_action("游戏模式", False, str(error))
                return
            if not (result or {}).get("ok"):
                self._set_status("游戏模式切换失败：%s" % ((result or {}).get("error") or "中台没接受"))
                log_action("游戏模式", False, str((result or {}).get("error") or "no-ok"))
                return
            self._set_status("游戏模式：已切到 %s" % label)
            log_action("游戏模式", True, pid)
            # 2026-11-14 用户要求：选了游戏就自动打开「屏幕识别」和「电脑声音」，
            # 用的是上次选好的截屏区域/电脑声音应用，不再单独开解说开关。
            try:
                if pid != "none":
                    settings.set("screen.enabled", True)
                    settings.set("desktop.enabled", True)
                    self._auto_game = ["screen", "desktop"]
                    for name in ("screen_vision", "desktop_listen"):
                        widget = getattr(self, name, None)
                        if widget is not None:
                            widget.setChecked(True)
                    self._set_status("游戏模式：已自动打开 屏幕识别 / 电脑声音")
            except (OSError, KeyError) as warn:
                log.warning("随游戏模式自动开屏幕/电脑声音失败：%s", warn)

        self._run_bg(call, done)


    def _player_float_alive(self) -> bool:
        """播放器悬浮在不在：先看自己拉起的进程，再按 pid 文件认（旧进程/重开控制台）。"""
        proc = getattr(self, "_player_float_proc", None)
        if proc is not None and proc.poll() is None:
            return True
        if proc is not None:
            self._player_float_proc = None
        try:
            with open(self._float_pid_file(), "r", encoding="utf-8-sig") as handle:
                pid = int(json.load(handle).get("pid") or 0)
        except Exception:  # noqa: BLE001 - pid 文件坏了就当没开
            pid = 0
        return bool(pid) and self._pid_alive(int(pid))


    def _set_player_float(self, on: bool) -> None:
        """开/关播放器悬浮，开关状态写进 ui.float_player。

        以前只有一个「悬浮/收回」按钮来回切，状态不落盘，重开控制台就丢；
        现在按真实进程状态判断，并且和设置在同一个入口。
        """
        import subprocess as _sp
        on = bool(on)
        alive = self._player_float_alive()
        if on and not alive:
            python = globals().get("PYTHON") or sys.executable
            self._player_float_proc = _sp.Popen(
                [python, "-X", "utf8", os.path.join(HERE, "player_float.py"),
                 "--parent", str(os.getpid())],
                cwd=HERE, creationflags=0x00000008,
                stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, stdin=_sp.DEVNULL)
            self.player_float_btn.setText("收回")
        elif not on and alive:
            proc = getattr(self, "_player_float_proc", None)
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001 - 进程可能已经在退，忽略
                    pass
                self._player_float_proc = None
            else:
                # 不是这个控制台开的：按 pid 文件里的进程杀
                try:
                    with open(self._float_pid_file(), "r", encoding="utf-8-sig") as handle:
                        pid = int(json.load(handle).get("pid") or 0)
                except Exception:
                    pid = 0
                if pid:
                    subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                                   capture_output=True, creationflags=0x08000000)
            self.player_float_btn.setText("悬浮")
        self._remember_float("ui.float_player", on)
        # 悬浮窗自己双击关掉时，这边要跟着把按钮改回「悬浮」，否则得点两下才能再打开
        timer = getattr(self, "_float_watch", None)
        if timer is not None and on:
            timer.start()


    def toggle_player_float(self) -> None:
        """播放器和排队拎成独立窗口，再点收回。"""
        self._set_player_float(not self._player_float_alive())


    def _watch_player_float(self) -> None:
        """轮询悬浮窗：它自己双击收回时，控制台按钮要跟着变回「悬浮」。

        以前只看自己 Popen 出来的那个进程，旧进程、重开控制台之后都对不上；
        现在以悬浮窗自己写的 pid 文件为准，谁开的都认。
        """
        proc = getattr(self, "_player_float_proc", None)
        if proc is not None and proc.poll() is not None:
            self._player_float_proc = None
            proc = None

        alive = proc is not None
        if not alive:
            path = self._float_pid_file()
            try:
                with open(path, "r", encoding="utf-8-sig") as handle:
                    pid = int(json.load(handle).get("pid") or 0)
            except Exception:
                pid = 0
            if pid:
                alive = self._pid_alive(pid)

        want = "收回" if alive else "悬浮"
        if self.player_float_btn.text() != want:
            self.player_float_btn.setText(want)
            # 状态变了就是用户（或悬浮窗自己）动了它，设置跟着改，下次启动按它恢复
            self._remember_float("ui.float_player", alive)
            try:
                import time as _t
                with open(os.path.join(state.HERE, "data", "float_watch.log"),
                          "a", encoding="utf-8") as fh:
                    fh.write(f"{_t.strftime('%H:%M:%S')} -> {want}\n")
            except Exception:
                pass


    def _refresh_live_mode(self) -> None:
        """定时对一下模式：设置里切成双平台后，卡片右上角要冒出切换按钮。

        请求必须放后台：中台没起时 get_json 要等 2 秒，放在界面线程会变成
        「每 5 秒卡一下、窗口拖不动」（用户实测反馈过，2026-11-06）。
        不走 _run_bg，免得每次轮询都闪一下转圈。

        2026-11-07 补：必须防重入。以前每 5 秒无条件 new 一个线程，
        开一晚上堆出几千个线程，threading.start() 自己都要等好几秒，
        主线程反而每 5 秒卡一下（console_hang.log 里 2392 条栈都指向这里）。
        """
        if getattr(self, "_live_mode_busy", False):
            return
        self._live_mode_busy = True

        def work():
            try:
                info = get_json(state.QUEUE + "/live/source", timeout=1.0) or {}
            except Exception:  # noqa: BLE001 - 轮询失败就当没变
                info = {}
            finally:
                self._live_mode_busy = False
            self._bg_ready.emit(self._apply_live_mode, info, None)

        threading.Thread(target=work, daemon=True).start()

    def _apply_live_mode(self, info, error=None) -> None:
        """后台拿到的模式回主线程再改界面。"""
        info = info or {}
        mode = str(info.get("mode") or "douyin")
        if mode == self._live_mode:
            # 模式没变也补一次：控制台刚起来时两栏还是「不筛」，得对齐到当前平台
            self._sync_chat_platform()
            return
        self._live_mode = mode
        if mode == "bilibili" and self._live_platform != "bilibili":
            self._live_platform = "bilibili"
        elif mode == "douyin" and self._live_platform != "douyin":
            self._live_platform = "douyin"
        self._apply_live_platform()
        self._sync_chat_platform()


    def _rounded_cover(self, pix, angle: float = 0.0):
        """封面绘制统一走 lib/cover.py（悬浮窗用的是同一个函数）。"""
        from lib.cover import render_cover
        return render_cover(pix, self.cover.width(), state.COVER_MODE, angle)


    def _spin_cover(self):
        """唱片模式下跟着播放状态转。"""
        if not self.isVisible() or self.isMinimized():
            return          # 收进托盘/最小化时 33ms 一次的重绘没必要
        if state.COVER_MODE != "vinyl" or getattr(self, "_cover_source", None) is None:
            return
        if getattr(self, "_cover_source", None).isNull():
            return
        # 拖动窗口时先不转，避免和窗口移动抢 CPU
        try:
            import ctypes
            if ctypes.windll.user32.GetAsyncKeyState(1) & 0x8000:
                return
        except Exception:
            pass
        if (self._now.get("playing") and not self._now.get("paused")):
            from lib.cover import CoverSpinner
            if not hasattr(self, "_cover_spinner"):
                self._cover_spinner = CoverSpinner()
            COVER_ANGLE = self._cover_spinner.tick(True)
            self.cover.setPixmap(self._rounded_cover(self._cover_source, COVER_ANGLE))


    def _fit_cover(self):
        if not hasattr(self, "player_card"):
            return
        # 封面四边留白一致：宽度 = 卡片内容宽度
        side = max(120, min(230, self.player_card.width() - 24))
        self.cover.setFixedSize(side, side)
        if hasattr(self, "_player_layout"):
            self._player_layout.setSpacing(10)
        if hasattr(self, "progress"):
            self.progress.setFixedWidth(side)
        if hasattr(self, "song"):
            self.song.setFixedWidth(max(120, self.player_card.width() - 24))
        if getattr(self, "_cover_source", None) is not None and not self._cover_source.isNull():
            self.cover.setPixmap(self._rounded_cover(self._cover_source))


    def _apply_ambient(self, data):
        if not data:
            return
        name = str(data.get("name") or "").strip()
        count = int(data.get("count") or 0)
        raw_mode = str(data.get("mode") or "random")
        # 刚切完模式的两三秒里，轮询缓存可能还是旧值，会把手动选的按钮刷回去。
        # 保护期内一律按用户刚选的那个显示，等中台回报同一个值再放开。
        want = getattr(self, "_mode_want", None)
        if want and time.time() - getattr(self, "_mode_set_at", 0) < 4.0:
            if raw_mode == want:
                self._mode_want = None
            else:
                raw_mode = want
        mode = {"random": "随机", "order": "顺序", "loop": "循环"}.get(raw_mode, "随机")
        enabled = bool(data.get("enabled"))
        self.ambient_toggle.setChecked(enabled)
        self._style_ambient(enabled)
        self._refresh_mode(raw_mode)
        current = str(getattr(self, "_now", {}).get("song") or "")
        playing = (" · 正在放《%s》" % current) if current else ""
        summary = ((f"背景歌单：{name}（{count} 首）· {mode}{playing}")
                   if name else "背景歌单：未选择")
        # 2026-11-14：背景歌单只作为「背景信息」，由 StatusBar 决定要不要显示，
        # 不再自己判断 4 秒保护期（那条逻辑会被其它直接 setText 的地方绕过）。
        if getattr(self, "_pending", 0) == 0:
            setter = getattr(self.status, "set_ambient", None)
            if callable(setter):
                setter(summary)
            elif time.time() - getattr(self, "_status_at", 0) > 4:
                self.status.setText(summary)


    def _refresh_ambient(self):
        self._apply_ambient(get_json(state.QUEUE + "/ambient"))


    def pick_ambient(self):
        """选背景歌单。按钮回调跑在主线程，所以查登录态/拉歌单全丢后台。

        以前整段在主线程：中台没起时三个请求串行各等 2 秒，窗口「出来了但拖不动」，
        post_json 抛 URLError 还会一路冒到 Qt 事件循环（console_fault.log 2026-11-06 18:38:55）。
        弹窗必须留在主线程，所以拆成「后台取数 → 主线程弹窗 → 后台落库」三段。
        """
        def call():
            try:
                status = get_json(state.QUEUE + "/netease/status")
            except Exception:  # noqa: BLE001 - 查不到状态就当没登录
                status = {}
            info = {"logged_in": bool(status.get("logged_in")), "playlists": None, "current_id": ""}
            if not info["logged_in"]:
                return info
            try:
                info["playlists"] = get_json(state.QUEUE + "/ambient/playlists")
            except Exception as error:  # noqa: BLE001 - 读歌单失败要说人话
                info["error"] = f"歌单读取失败：{str(error)[:40]}"
                return info
            try:
                info["current_id"] = str((get_json(state.QUEUE + "/ambient") or {}).get("playlist_id") or "")
            except Exception:  # noqa: BLE001 - 读不到当前歌单就当没选过
                info["current_id"] = ""
            return info

        self._run_bg(call, self._after_ambient_status)

    def _after_ambient_status(self, info, error):
        """后台查完登录态回到主线程：没登录先登录，登录了就直接弹歌单。"""
        if error is not None:
            self._set_status(f"歌单读取失败：中台没响应（{str(error)[:40]}）")
            return
        info = info or {}
        if not info.get("logged_in"):
            self._login_then_pick()
            return
        if info.get("error"):
            self._set_status(info["error"])
            return
        data = info.get("playlists") or {}
        if not data.get("ok"):
            self._set_status("歌单读取失败：" + str(data.get("error") or ""))
            return
        self._show_playlist_dialog(data.get("items") or [], info.get("current_id") or "")

    def _login_then_pick(self):
        """没登录：弹 cookie 框（主线程），登录请求丢后台，成功了再回到选歌单。"""
        cookie, ok = self.ask_cookie()
        if not ok or not cookie:
            return

        def call():
            return post_json(state.QUEUE + "/netease/login", {"cookie": cookie})

        def done(result, error):
            if error is not None:
                self._set_status(f"登录失败：中台没响应（{str(error)[:40]}）")
                return
            result = result or {}
            if not result.get("ok"):
                self._set_status("登录失败：" + str(result.get("error") or "cookie 无效"))
                return
            self._set_status("已登录：" + str(result.get("nickname") or ""))
            self.pick_ambient()

        self._run_bg(call, done)

    def _show_playlist_dialog(self, items, current_id):
        """主线程弹歌单；选中后落库和「点第一首」都在后台做。"""
        dialog = PlaylistDialog(self, items, current_id)
        accepted = dialog.exec() == QDialog.Accepted
        selected = dict(dialog.selected or {})
        dialog.deleteLater()   # 回主线程销毁，别让 GC 在下载线程里析构窗口
        if not accepted or not selected:
            return
        playlist_id = str(selected.get("id") or "")

        def call():
            result = post_json(state.QUEUE + "/ambient", {"playlist": playlist_id})
            if not result.get("ok"):
                return {"result": result, "ambient": None}
            # 选完直接开播：打开自动播放，并立刻点第一首，别让播放器空着
            post_json(state.QUEUE + "/ambient", {"enabled": True})
            try:
                songs = get_json(state.QUEUE + "/ambient/songs").get("songs") or []
                if songs:
                    first = songs[0]
                    verdict = post_json(state.QUEUE + "/song/request",
                                        {"song": first.get("name") or "",
                                         "song_id": first.get("id") or "",
                                         "user": "背景歌单", "source": "ambient",
                                         "mode": "original"})
                    if not verdict.get("ok"):
                        log.info("背景歌单首曲没排上：%s",
                                 verdict.get("note") or verdict.get("reason"))
            except Exception as error:  # noqa: BLE001 - 点首曲失败不影响歌单切换
                log.info("背景歌单首曲提交失败：%s", str(error)[:60])
            try:
                ambient = get_json(state.QUEUE + "/ambient")
            except Exception:  # noqa: BLE001 - 读回失败就不刷界面，下一拍轮询会补
                ambient = None
            return {"result": result, "ambient": ambient}

        def done(payload, error):
            if error is not None:
                self._set_status(f"设置失败：中台没响应（{str(error)[:40]}）")
                return
            payload = payload or {}
            result = payload.get("result") or {}
            if not result.get("ok"):
                self._set_status("设置失败：" + str(result.get("error")))
                return
            self._set_status(f"背景歌单：{result.get('name')}（{result.get('count')} 首）· "
                             f"{'随机' if result.get('mode') == 'random' else result.get('mode')}")
            if payload.get("ambient"):
                self._apply_ambient(payload["ambient"])
            else:
                self._refresh_ambient()

        self._run_bg(call, done)


    def show_songs(self):
        """看当前歌单的曲目：两个查询丢后台，弹窗回主线程。"""
        def call():
            data = get_json(state.QUEUE + "/ambient/songs")
            songs = data.get("songs") or []
            now = {}
            if songs:
                try:
                    now = get_json(state.QUEUE + "/state") or {}
                except Exception:  # noqa: BLE001 - 读不到状态就不标「正在放」
                    now = {}
            return {"songs": songs, "name": str(data.get("name") or ""), "now": now}

        self._run_bg(call, self._after_songs_list)

    def _after_songs_list(self, data, error):
        if error is not None:
            self._set_status(f"曲目读取失败：中台没响应（{str(error)[:40]}）")
            return
        data = data or {}
        songs = data.get("songs") or []
        if not songs:
            self._set_status("先选一个歌单，再看列表")
            return
        now = data.get("now") or {}
        cur = now.get("current") or {}
        try:
            dialog = SongsDialog(self, data.get("name") or "", songs,
                                 current=(cur.get("song_id") or "", cur.get("song") or ""))
        except Exception as error:  # noqa: BLE001
            log.error("[列表] 建对话框失败：%r", error)
            self._set_status(f"列表打不开：{str(error)[:40]}")
            return
        accepted = dialog.exec() == QDialog.Accepted
        picked = dict(dialog.picked or {})
        # 固定回主线程销毁：交给 GC 的话，最后一个引用可能在下载线程里释放，
        # Qt 会在子线程析构带定时器的窗口（Timers cannot be stopped from another thread）。
        dialog.deleteLater()
        if accepted and picked:
            # 提交丢后台，别让界面卡在等接口上；闭包只拿纯字典，不碰对话框
            def submit(info=picked):
                # 选中就放：不排队，直接把歌单进度定位到这首并立刻播放（参考音乐软件）
                return post_json(state.QUEUE + "/ambient/play",
                                 {"song_id": info.get("id") or ""})

            def submitted(result, error):
                if error is not None:
                    self._set_status(f"切歌失败：中台没响应（{str(error)[:40]}）")
                    return
                result = result or {}
                if result.get("ok") is False:
                    self._set_status("没切成：" + str(result.get("error") or ""))
                    return
                extra = result.get("note") or ""
                self._set_status(f"正在放《{picked.get('name')}》，后面按当前播放方式继续"
                                 + (f"·{extra}" if extra else ""))

            self._run_bg(submit, submitted)


    def set_play_mode(self, mode):
        """切播放方式：只做两件事——立刻点亮、后台发请求。

        不再在界面线程里同步请求，也不再用信号回调更新界面（跨线程回调是之前
        崩溃的来源之一）。真实状态由每两秒一次的轮询带回来，靠 4 秒保护期避免
        旧缓存把手动选的值刷回去。
        """
        mode = str(mode or "random")
        self._mode_want = mode
        self._mode_set_at = time.time()
        self._refresh_mode(mode)
        names = {"random": "随机", "order": "顺序", "loop": "循环"}

        def work():
            try:
                post_json(state.QUEUE + "/ambient", {"mode": mode})
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()
        self._set_status("播放方式：%s" % names.get(mode, mode))


    def _refresh_mode(self, mode):
        for key, button in getattr(self, "mode_buttons", {}).items():
            button.setChecked(key == mode)
        self._mode = mode


    def _style_ambient(self, on: bool) -> None:
        """背景歌单开关：开＝主题色实底，关＝透明无底色。"""
        if not hasattr(self, "ambient_toggle"):
            return
        self.ambient_toggle.setText("开" if on else "关")
        if on:
            palette = state.tokens()
            self.ambient_toggle.setStyleSheet(
                f"QPushButton#ambientText{{background:{palette['accent']};"
                f"color:{palette['accent_on']};border:none;"
                f"border-radius:13px;font-size:12pt;}}")
        else:
            palette = state.tokens()
            self.ambient_toggle.setStyleSheet(
                f"QPushButton#ambientText{{background:transparent;color:{palette['muted']};"
                f"border:1px solid {palette['border']};border-radius:13px;font-size:12pt;}}")


    def set_ambient_enabled(self, enabled):
        if enabled and "未选择" in self.status.text():
            self._set_status("先在右边选一个歌单，再打开自动播放")
            self.ambient_toggle.setChecked(False)
            self._style_ambient(False)
            return
        self._set_status("背景歌单：正在切换…")

        def call():
            try:
                post_json(state.QUEUE + "/ambient", {"enabled": bool(enabled)})
            except Exception:
                pass

            return bool((get_json(state.QUEUE + "/ambient") or {}).get("enabled"))

        def done(actual, error):
            if error is not None:
                self._set_status("背景歌单：读不到实际状态（%s）" % str(error)[:30])
                return
            self._set_status("背景歌单：%s（已生效）" % ("开" if actual else "关"))

        self._run_bg(call, done)


    def _sync_cover_buttons(self):
        for key, button in getattr(self, "cover_buttons", {}).items():
            button.setChecked(key == state.COVER_MODE)


    def set_cover_mode(self, mode):
        state.COVER_MODE = mode
        state.THEME["cover_mode"] = mode
        save_theme(state.THEME)
        for key, button in getattr(self, "cover_buttons", {}).items():
            button.setChecked(key == mode)
        if getattr(self, "_cover_source", None) is not None and not self._cover_source.isNull():
            self.cover.setPixmap(self._rounded_cover(self._cover_source))
        self.update()


    def _progress_style(self, color=None):
        accent = color or state.ACCENT
        return (f"QProgressBar{{border:none;background:{state.tokens()['disabled_bg']};"
                "border-radius:2px;}"
                f"QProgressBar::chunk{{background:{accent};border-radius:2px;}}")


class FloatMixin:
    """FloatMixin（P7 拆出来的方法组）。"""

    def _remember_float(self, key: str, on: bool) -> None:
        """把某个悬浮窗的开关记进设置：重开控制台时按它恢复。"""
        try:
            settings.set(key, bool(on))
        except Exception as error:  # noqa: BLE001 - 记不住只影响下次恢复，不能拦住开关
            log.warning(f"悬浮窗状态写入设置失败 {key}={on}：{error}")


    def _float_pid_file(self) -> str:
        return os.path.join(state.HERE, "data", "float_pid.json")


    def _chat_float_open(self, channel: str) -> bool:
        window = (getattr(self, "_chat_windows", {}) or {}).get(channel)
        return window is not None and window.isVisible()


    def _chat_float_key(self, channel: str) -> str:
        return "ui.float_chat_mic" if channel == "mic" else "ui.float_chat_live"


    def _set_chat_float(self, channel: str, on: bool) -> None:
        """开/关某一路对话悬浮，并把状态写进 ui.float_chat_*（重开控制台按它恢复）。"""
        on = bool(on)
        if on:
            self._open_chat_float(channel)
        else:
            window = getattr(self, "_chat_windows", {}).get(channel)
            if window is not None and window.isVisible():
                window.close()  # closeEvent 里统一收回
        self._remember_float(self._chat_float_key(channel), self._chat_float_open(channel))


    def toggle_chat_float(self, channel: str = "mic") -> None:
        """把某一路对话拎成独立窗口；再点收回。两路可以同时开。

        2026-11-03 用户反馈「只能开一个、开了观众就开不了我的」：上一版为了修
        「切换乱跳」把另一个窗口关掉了，方向错了。现在两窗独立、可同时开，
        首次打开默认上下拼成一列（我在上、观众在下），拖到对方边缘还会磁吸对齐。
        """
        self._set_chat_float(channel, not self._chat_float_open(channel))


    def _open_chat_float(self, channel: str) -> None:
        windows = getattr(self, "_chat_windows", {"mic": None, "live": None})
        window = windows.get(channel)
        if window is not None and window.isVisible():
            return
        if window is None:
            window = ChatWindow(channel, on_close=lambda ch=channel: self._restore_chat(ch),
                                platform=getattr(self, "_live_platform", ""))
            windows[channel] = window
        # 位置：ChatWindow 构造时已按自己的 per-channel 文件还原；只有「从没存过」才给默认列
        if not os.path.isfile(window._pos_file()):
            other = windows.get("live" if channel == "mic" else "mic")
            if other is not None and other.isVisible():
                og = other.geometry()
                if channel == "mic":
                    x, y = og.x(), og.y() - window.height() - 8   # 我在上
                else:
                    x, y = og.x(), og.bottom() + 8                # 观众在下
            else:
                x = self.x() + self.width() + 14
                y = self.y()
            window.move(x, y)
        # 完整夹回屏内：贴边允许，绝不许跑屏外只剩一条
        geo = window.geometry()
        screen = QGuiApplication.screenAt(geo.center()) or QGuiApplication.screenAt(
            self.frameGeometry().center()) or QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            x = min(max(area.left(), geo.x()), area.right() - geo.width() + 1)
            y = min(max(area.top(), geo.y()), area.bottom() - geo.height() + 1)
            if (x, y) != (geo.x(), geo.y()):
                window.move(x, y)
        window.show()
        window.raise_()
        # 控制台里的预览保留，不要藏起来；按钮文字换成“收回”即可
        self.float_btns[channel].setText("收回")


    def _chat_geo_file(self) -> str:
        return os.path.join(HERE, "data", "chat_float.json")


    def _load_chat_geo(self, channel: str):
        """两路共用一份位置：切到另一路时窗口不该跳到别的位置去。"""
        try:
            with open(self._chat_geo_file(), "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
            row = data.get("shared") or data.get(channel)
            if isinstance(row, list) and len(row) == 4:
                return [int(v) for v in row]
        except Exception:
            pass
        return None


    def _save_chat_geo(self, channel: str, window) -> None:
        if window is None:
            return
        try:
            data = {}
            path = self._chat_geo_file()
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8-sig") as handle:
                    data = json.load(handle) or {}
            g = window.geometry()
            data["shared"] = [g.x(), g.y(), g.width(), g.height()]
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
        except Exception:
            pass


    def _bump_float_font(self, delta: int) -> None:
        """悬浮窗字号加减：写进 float_style，两个悬浮窗 1 秒内自己跟着换。"""
        try:
            from lib import float_style
            float_style.write_font(float_style.read_font() + int(delta))
        except Exception:
            return
        self._sync_float_font_labels()


    def _sync_float_font_labels(self) -> None:
        try:
            from lib import float_style
            value = str(float_style.read_font())
        except Exception:
            return
        for label in getattr(self, "_float_font_labels", []):
            try:
                label.setText(value)
            except Exception:
                pass


    def _restore_floats(self) -> None:
        """按保存的开关恢复悬浮窗。"""
        try:
            if settings.get("ui.float_player"):
                self._set_player_float(True)
            for key, channel in (("ui.float_chat_mic", "mic"),
                                 ("ui.float_chat_live", "live")):
                if settings.get(key):
                    self._set_chat_float(channel, True)
        except Exception as error:  # noqa: BLE001 - 恢复失败不能拦住控制台启动
            log.warning(f"悬浮窗恢复失败：{error}")


    def _close_all_floats(self) -> None:
        """退出前把悬浮窗全收掉：对话窗直接关，播放器悬浮是独立进程要杀掉。"""
        windows = getattr(self, "_chat_windows", None) or {}
        for channel, window in list(windows.items()):
            try:
                window.close()
            except Exception:
                pass
            windows.pop(channel, None)
        proc = getattr(self, "_player_float_proc", None)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
            self._player_float_proc = None
        else:
            # 不是这次开的也认 pid 文件，旧进程一起收掉
            try:
                with open(self._float_pid_file(), "r", encoding="utf-8-sig") as handle:
                    pid = int(json.load(handle).get("pid") or 0)
            except Exception:
                pid = 0
            if pid and self._pid_alive(pid):
                try:
                    subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                                   capture_output=True, creationflags=0x08000000)
                except Exception:
                    pass
        try:
            path = self._float_pid_file()
            if os.path.isfile(path):
                os.remove(path)
        except Exception:
            pass


class SettingsMixin:
    """SettingsMixin（P7 拆出来的方法组）。"""

    def _collect_states(self) -> dict:
        return {item["id"]: service_running(item) for item in SERVICES}


    def adjust_balance(self, total: float) -> None:
        """把真实余额写进记账快照（走 hub 的 /usage/balance/adjust）。"""
        result = post_json(state.QUEUE + "/usage/balance/adjust", {"total": float(total)})
        if not (result or {}).get("ok"):
            raise RuntimeError("校正余额失败")
        self._usage_want_refresh = True
        self._set_status(f"余额已校正为 ¥{float(total):.2f}")

    def open_usage_dialog(self) -> None:
        """点底栏今日花费：拉一次汇总 + 最近 20 笔，弹记账明细。

        两个查询丢后台（中台卡的时候界面不能跟着顿），弹窗回主线程。
        """
        from console_dialogs import UsageDialog

        def call():
            summary = get_json(state.QUEUE + "/usage/summary?range=today") or {}
            detail = get_json(state.QUEUE + "/usage/last?limit=20") or {}
            return (summary, detail)

        def done(result, error):
            if error is not None:
                self._set_status(f"记账明细读取失败：中台没响应（{str(error)[:40]}）")
                return
            summary, detail = result
            dialog = UsageDialog(self, summary, (detail or {}).get("items") or [],
                                 on_refresh=self.refresh_usage_now,
                                 on_adjust=self.adjust_balance)
            try:
                dialog.exec()
            finally:
                dialog.deleteLater()

        self._run_bg(call, done)

    def refresh_usage_now(self) -> None:
        """点标题栏余额：不等 20 秒轮询，下一拍就去拉一次用量。"""
        self._usage_want_refresh = True
        self._set_status("正在刷新余额…")


    def _sync_spend_label(self) -> None:
        """余额（标题栏）和今日花费（底栏）：数据来自记账服务，没数据就保持空着。

        两个口径分开看：今日花费是本机按价目表估的，余额是官方余额真的掉了多少，
        差值写在余额的悬停提示里，方便判断价目表要不要校准。
        """
        data = getattr(self, "_usage_cache", None)
        if not isinstance(data, dict) or data.get("ok") is False:
            return
        today = float(data.get("cost") or 0.0)
        balance = data.get("balance") or {}
        self._sync_balance_label(balance, today)

        text = f"今日消费 ¥{today:.2f}"
        if self.spend.text() == text:
            return
        self.spend.setText(text)
        parts = []
        for row in data.get("by_channel") or []:
            name = {"live": "直播", "qq": "QQ", "other": "其它"}.get(row.get("name"), row.get("name"))
            parts.append(f"{name} ¥{float(row.get('cost') or 0):.2f}")
        parts.append(f"{int(data.get('tokens') or 0):,} tok / {int(data.get('calls') or 0)} 次")
        self.spend.setToolTip("今日花费（本机估算）：" + " · ".join(parts))


    def _sync_balance_label(self, balance: dict, today: float) -> None:
        """标题栏余额：低于 10 元固定标红。

        2026-11-12 用户定：删掉「今日预算」「余额预警」两个设置项，
        阈值写死成 LOW_BALANCE，不再让用户配。
        """
        label = getattr(self.titlebar, "balance", None)
        if label is None:
            return

        if not balance.get("ok"):
            # 模型不是 DeepSeek 时，余额算不出来：直接说明，不留一个空位置让人猜
            note = str(balance.get("hint") or "")
            if note:
                text, tip = "余额 —", note
            else:
                text, tip = "", "余额还没采到（记账服务每 60 秒查一次）"
            color = ""
        else:
            total = float(balance.get("total") or 0.0)
            text = f"余额 ¥{total:.2f}"
            observed = float(balance.get("observed_today") or 0.0)
            estimate = float(balance.get("estimate_since") or 0.0)
            tips = [f"官方余额 ¥{total:.2f}"]
            if observed:
                since = balance.get("since")
                window = time.strftime("%H:%M", time.localtime(since)) if since else ""
                tips.append(f"观测消费 ¥{observed:.2f}（官方口径，自 {window} 起）")
                if estimate:
                    gap = estimate - observed
                    tips.append(f"本机同期估算 ¥{estimate:.2f}"
                                f"（差 {gap:+.2f}，{'估多了' if gap > 0 else '估少了'}）")
            if float(balance.get("observed_topup") or 0.0):
                tips.append(f"累计充值/赠金 ¥{float(balance['observed_topup']):.2f}")
            if total < LOW_BALANCE:
                tips.append(f"低于 {LOW_BALANCE:.0f} 元，自动标红")
            tip = " · ".join(tips)
            color = state.tokens()["danger"] if total < LOW_BALANCE else ""
        if label.text() != text:
            label.setText(text)
        label.setToolTip(tip)
        name = "danger" if color else "titleMeta"
        if label.objectName() != name:
            label.setObjectName(name)
            style = label.style()
            style.unpolish(label)
            style.polish(label)
            label.update()
        # 今日预算已删除：底栏的「今日消费」不再按预算标红，只保留默认样式
        if hasattr(self, "spend"):
            self.spend.setStyleSheet("")


    def _on_screen_pick(self, _index: int = 0) -> None:
        """面板上选完屏幕立刻生效（设置页那边是点保存才提交）。"""
        combo = getattr(self, "screen_pick", None)
        if combo is None:
            return
        value = str(combo.currentData() or "none")
        try:
            # 「不看屏幕」＝关掉屏幕识别；选了具体屏幕＝开（同游戏解说那套逻辑）
            on = value != "none"
            settings.set("screen.enabled", on)
            keep = getattr(self, "screen_vision", None)
            if keep is not None:
                keep.setChecked(on)
            if on:
                post_json(state.QUEUE + "/screen/target", {"value": value})
        except Exception as error:  # noqa: BLE001 - 失败要说出来，不能假装切了
            log.warning("[面板] 切换识别屏幕失败：%s", error)
            self._set_status(f"切换识别屏幕失败：{error}")

    def set_screen_vision(self, enabled: bool) -> None:
        """屏幕识别开关：关掉就停截屏线程，别在后台白跑。"""
        self._set_status("屏幕识别：正在切换…")

        def call():
            post_json(state.QUEUE + "/screen/vision", {"on": bool(enabled)})

        def done(_result, error):
            if error is not None:
                self._set_status(f"屏幕识别开关没生效：{error}")
                log_action("屏幕识别", False, str(error))
            else:
                log_action("屏幕识别，设为%s" % ("开" if enabled else "关"), True)
                # 中台已经把文件写了；注册表跟上，界面读一处就对
                try:
                    settings.set("screen.enabled", bool(enabled))
                except Exception as error2:  # noqa: BLE001 - 注册表写失败不影响开关本身
                    log.warning(f"屏幕识别写入设置注册表失败：{error2}")
                # 读回中台的真实状态，不是照着按钮念
                self._confirm_state(
                    "屏幕识别",
                    lambda: bool((get_json(state.QUEUE + "/screen/vision") or {}).get("enabled")),
                    bool(enabled))

        self._run_bg(call, done)


    def set_mic_enabled(self, enabled: bool) -> None:
        """开关一动立刻落盘，并通知中台开关麦克风读取。"""
        save_mic_enabled(bool(enabled))
        self.mic_enabled.setChecked(bool(enabled))
        self._set_status("读麦克风：正在切换…")

        def call():
            body = json.dumps({"on": bool(enabled)}).encode("utf-8")
            request = urllib.request.Request(
                state.QUEUE + "/mic/enable", data=body,
                headers={"Content-Type": "application/json"})
            urllib.request.urlopen(request, timeout=10).read()

        def done(_result, error):
            if error is not None:
                self._set_status(f"麦克风开关没生效：{error}")
                log_action("读麦克风", False, str(error))
            else:
                log_action("读麦克风，设为%s" % ("开" if enabled else "关"), True)
                self._confirm_state(
                    "读麦克风",
                    lambda: bool((get_json(state.QUEUE + "/health") or {}).get("mic_on")),
                    bool(enabled))

        self._run_bg(call, done)

    def sync_mic_state(self) -> None:
        """开程序时把「读麦克风」的实际开关推给中台，重新打开一次设备。

        上次关程序时中台把采集停了，但开关本身还记着「开」；
        不手动点一下就一直没声音（2026-11-08 用户反馈）。
        """
        want = bool(load_mic_enabled())
        body = json.dumps({"on": want}).encode("utf-8")

        def call():
            request = urllib.request.Request(
                state.QUEUE + "/mic/enable", data=body,
                headers={"Content-Type": "application/json"})
            urllib.request.urlopen(request, timeout=10).read()

        def done(_result, error):
            if error is not None:
                log.info("开机同步麦克风状态失败：%s", str(error)[:60])
            else:
                log.info("开机同步麦克风状态：%s", "开" if want else "关")

        self._run_bg(call, done)


    def set_desktop_enabled(self, enabled: bool) -> None:
        """电脑声音监听开关：关掉就停回环，省 CPU。"""
        try:
            settings.set("desktop.enabled", bool(enabled))
        except Exception as error:  # noqa: BLE001 - 落盘失败要回弹按钮，不能装作成功
            self.desktop_listen.setChecked(load_desktop_enabled())
            self._set_status(f"电脑声音保存失败：{error}")
            return
        self.desktop_listen.setChecked(bool(enabled))
        self._set_status("听电脑声音：正在切换…")

        def call():
            body = json.dumps({"on": bool(enabled)}).encode("utf-8")
            request = urllib.request.Request(
                state.QUEUE + "/desktop/enable", data=body,
                headers={"Content-Type": "application/json"})
            urllib.request.urlopen(request, timeout=10).read()

        def done(_result, error):
            if error is not None:
                self._set_status(f"电脑声音开关没生效：{error}")
                log_action("听电脑声音", False, str(error))
            else:
                log_action("听电脑声音，设为%s" % ("开" if enabled else "关"), True)
                self._confirm_state(
                    "听电脑声音",
                    lambda: bool((get_json(state.QUEUE + "/health") or {}).get("desktop_on")),
                    bool(enabled))

        self._run_bg(call, done)


    def _sync_frequency_lock(self, force: bool = False, sync_pet: bool = True) -> list:
        """主面板显示统一回复性能的实际档位与最终主动间隔。

        档位、句数、上下文和倍率只从 reply_performance 来，界面不再手算 factor；
        关闭或间隔为 0 时状态栏必须显示“已关闭”，不能留着旧间隔。
        """
        if getattr(self, "status", None) is None:
            return []
        combo = getattr(self, "chat_frequency", None)
        if combo is None:
            return []
        try:
            state, _text, allowed = proactive_values()
        except Exception:  # noqa: BLE001 - 读不到就保持可点
            return []
        automatic = bool(state.get("automatic"))
        current = str(state.get("frequency") or "quiet")
        index = combo.findData(current)
        if index >= 0:
            combo.blockSignals(True)
            combo.setCurrentIndex(index)
            combo.blockSignals(False)
        combo.setEnabled(not automatic)
        if automatic:
            combo.setToolTip("自动调频正在使用实际活跃度对应的档位")
        else:
            combo.setToolTip("主动发言间隔和上下文由统一回复性能计算；0 表示暂停全部")
        gap = float(state.get("active_gap") or 0) if allowed else 0.0
        written = []
        applied = getattr(self, "_speech_gap_applied", None)
        try:
            if gap <= 0:
                if sync_pet and applied != 0:
                    written = sync_pet_speech_gap(3600, 3600)
                    self._speech_gap_applied = 0.0
            elif sync_pet and applied != round(gap, 1):
                written = sync_pet_speech_gap(gap, gap * 2)
                self._speech_gap_applied = round(gap, 1)
        except Exception as error:  # noqa: BLE001 - 同步失败不影响面板
            log.warning("主动发言同步桌宠失败：%s", error)
        key = (allowed, automatic, current, round(gap, 1),
               int(state.get("sentence_limit") or 0), str(state.get("context_profile") or ""))
        if force or key != getattr(self, "_proactive_key", None):
            self._proactive_key = key
            if force or automatic or not allowed or gap <= 0:
                self._set_status(proactive_status_text(state, allowed))
        return written

    def _sync_panel_controls(self) -> None:
        """设置保存后，主面板显示同一份已保存值，不重复触发开关回调。"""
        bindings = {
            "reply_voice": "voice.reply", "mic_enabled": "mic.enabled",
            "desktop_listen": "desktop.enabled", "mic_reply_all": "mic.reply_all",
            "auto_frequency": "chat.auto_frequency", "chat_recall": "chat.recall",
            "voice_direct": "voice.direct", "voice_tools": "voice.direct_tools",
            "voice_web": "voice.direct_web", "bubble_each": "billing.bubble",
            "welcome_on": "live.welcome", "gift_on": "live.gift", "follow_on": "live.follow",
            "require_gift": "song.require_gift", "moderator_free": "song.moderator_free",
            "gift_voice": "gift.thanks_voice", "commentary_on": "commentary.enabled",
        }
        for attribute, key in bindings.items():
            widget = getattr(self, attribute, None)
            if widget is not None:
                widget.setChecked(bool(settings.get(key)))
        stepper = getattr(self, "live_cost_stepper", None)
        if stepper is not None:
            stepper.set_value(settings.get("song.cost", 20))
        name = getattr(self, "live_cost_name", None)
        if name is not None:
            labels = LIVE_PLATFORM_LABELS.get(getattr(self, "_live_platform", "douyin"),
                                              LIVE_PLATFORM_LABELS["douyin"])
            name.setText(labels["cost"])
        sync_cost = getattr(self, "_sync_cost_enabled", None)
        if callable(sync_cost):
            sync_cost(bool(settings.get("song.require_gift", False)))

    def set_chat_frequency(self, _index: int = 0) -> None:
        """说话频率：一个下拉同时管中台主动发言和桌宠自主说话。

        最终间隔和档位统一取 reply_performance.effective()，界面不再手写倍率，
        也不再把间隔截在 600 秒；0 表示暂停全部主动发言。
        """
        value = str(self.chat_frequency.currentData() or "quiet")
        try:
            save_chat_frequency(value)
        except OSError as error:
            self._set_status(f"说话频率保存失败：{error}")
            return
        written = self._sync_frequency_lock(force=True)
        try:
            state, _text, allowed = proactive_values()
        except Exception:  # noqa: BLE001 - 读不到就只保留同步结果
            return
        tail = ""
        if allowed and float(state.get("active_gap") or 0) > 0:
            tail = "，桌宠已同步" if written else "，桌宠配置没找到（只改中台）"
        self._set_status(proactive_status_text(state, allowed) + tail)

    def refresh_setup_state(self) -> None:
        """按**上次**自检结果更新横幅；启动时不再探测。

        2026-11-12 用户反馈：向导本该只在打开时运行，但启动控制台会闪两个黑窗口。
        根因是启动时跑了一次自检，而自检要拉 nvidia-smi（GUI 进程拉起控制台
        程序就会弹窗），而且显卡被探了两遍。现在启动只读 data/setup_state.json，
        一个子进程都不拉；真正的探测只在用户打开向导时发生。
        """
        from lib import setup_check

        banner = getattr(self, "setup_banner", None)
        if banner is None:
            return
        state = setup_check.load_state()
        if state and setup_check.banner_dismissed(state):
            banner.setVisible(False)
            return
        try:
            from lib import version as _version

            current = _version.version()
        except Exception:  # noqa: BLE001 - 读不到版本就当没变化
            current = ""
        # 版本变了说明程序刚更新过：旧结论可能已经过时（例如升级前报「没填 Key」，
        # 升级后其实能从 AstrBot 提供商拿到 key）。只在版本变化时后台重探一次，
        # 不是每次启动都探——那样会反复拉起 nvidia-smi，控制台启动时闪黑窗口。
        if state and current and str(state.get("version") or "") != current:
            self.setup_banner_text.setText("程序已更新，正在按当前配置重新自检…")
            banner.setVisible(True)

            def work() -> None:
                try:
                    setup_check.save_state(setup_check.check_all())
                except Exception:  # noqa: BLE001 - 自检失败不影响界面
                    pass

            # 定时器排在主线程里（这里就在主线程），探测完回来自动刷新横幅；
            # 不在 work 线程里碰控件——Qt 控件只能主线程改。
            QTimer.singleShot(5000, self.refresh_setup_state)
            threading.Thread(target=work, daemon=True).start()
            return
        if not state:
            # 从没做过检查：提示入口，但不偷偷去探
            self.setup_banner_text.setText("还没做首次设置检查 → 点右边打开向导")
            banner.setVisible(True)
            return
        self.setup_banner_text.setText(setup_check.summary(state))
        banner.setVisible(int(state.get("missing") or 0) > 0)

    def dismiss_setup_banner(self) -> None:
        """点横幅上的 ×：记住这次结论，缺的项目或版本变了才再提示。"""
        from lib import setup_check

        banner = getattr(self, "setup_banner", None)
        if banner is not None:
            banner.setVisible(False)
        try:
            state = setup_check.load_state() or {}
            setup_check.dismiss_banner(state)
        except Exception as error:  # noqa: BLE001 - 记不住也不影响用
            import logging

            logging.getLogger("pymss.console").debug("记不住横幅关闭状态：%s", error)

    def maybe_show_first_run_wizard(self) -> None:
        """只在首次运行时弹一次向导；之后永不自动弹（横幅和设置里还能手动打开）。"""
        data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
        marker = os.path.join(data_dir, "setup_wizard.done")
        if os.path.exists(marker):
            return
        # 老用户升级：已经有自检结论说明跑过，不再打扰，只补标记
        ran_before = os.path.isfile(os.path.join(data_dir, "setup_state.json"))
        try:
            os.makedirs(data_dir, exist_ok=True)
            with open(marker, "w", encoding="utf-8") as handle:
                handle.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\n")
        except OSError as error:  # noqa: BLE001 - 写不了标记也不能弹两次
            import logging

            logging.getLogger("pymss.console").debug("写不了向导标记：%s", error)
        if ran_before:
            return
        self.open_setup_wizard()

    def open_setup_wizard(self) -> None:
        """打开首次设置向导；关掉后重新自检，横幅跟着变。

        样式表直接取主窗口那份（规范 H15：参数只有一个来源）。
        自检在向导自己的后台线程里跑（result=None），窗口立刻就能出来，
        不会因为 nvidia-smi / 端口探测把主线程卡住几秒。
        """
        from console_dialogs import SetupWizardDialog

        dialog = SetupWizardDialog(self, style=self.styleSheet(),
                                   on_open_settings=self.open_settings_dialog)
        dialog.exec()
        dialog.deleteLater()
        self.refresh_setup_state()

    def set_chat_recall(self, enabled: bool) -> None:
        """主动发言：开关一动立刻落盘，并走既有控制方法同步桌宠间隔。"""
        try:
            save_chat_recall(bool(enabled))
        except OSError as error:
            self.chat_recall.setChecked(load_chat_recall())
            self._set_status(f"主动发言保存失败：{error}")
            return
        self.chat_recall.setChecked(bool(enabled))
        self._sync_frequency_lock(force=True)

    def set_reply_voice(self, enabled: bool) -> None:
        """开关一动立刻落盘，适配器下一次回复就按新方式走。"""
        try:
            save_reply_voice(bool(enabled))
        except OSError as error:
            self.reply_voice.setChecked(load_reply_voice())
            self._set_status(f"回复方式保存失败：{error}")
            return
        self.reply_voice.setChecked(bool(enabled))
        # 2026-11-14：屏幕描述不再单独发声，语音服务只跟「语音回复」开关走
        power_on = bool(enabled)
        self._set_status("正在切换语音服务…（最多等 40 秒）"
                         if power_on or not enabled else "正在切换语音服务…")

        def call():
            body = json.dumps({"on": power_on}).encode("utf-8")
            request = urllib.request.Request(
                state.QUEUE + "/tts/power", data=body,
                headers={"Content-Type": "application/json"})
            urllib.request.urlopen(request, timeout=40).read()

        def done(_result, error):
            if error is not None:
                self._set_status(f"语音服务切换失败：{error}")
                return
            # 读回文件里的真实值，顺带确认语音服务端口状态
            self._confirm_state("语音回复", load_reply_voice, bool(enabled))

        self._run_bg(call, done)


    def _confirm_state(self, name: str, reader, expect=None) -> None:
        """去读真实状态（文件/接口），把读到的结果写状态栏；对不上就直说没生效。

        2026-11-03 用户要求：底部不能只显示「我刚设成了什么」，要显示「实际现在是什么」。
        reader 是零参函数，返回真实值（bool/int/str），可以读文件也可以请求接口。
        """

        def done(value, error):
            if error is not None:
                self._set_status("%s：读不到实际状态（%s）" % (name, str(error)[:30]))
                return
            if isinstance(value, bool):
                actual = "开" if value else "关"
                if expect is None or bool(value) == bool(expect):
                    self._set_status("%s：%s（已生效）" % (name, actual))
                else:
                    self._set_status("%s：设成%s，实际是%s（没生效）"
                                     % (name, "开" if expect else "关", actual))
            else:
                self._set_status("%s：%s（已生效）" % (name, value))

        self._run_bg(reader, done)


    def _save_live_value(self, key: str, value) -> None:
        log_action("直播设置 %s = %s（两边共用）" % (key, value), True)
        # 只有一个来源：settings.json；两边共用一份，改哪个平台都跟着变
        settings.set(LIVE_SETTING_KEYS.get(key, key), value)
        # 状态栏写「实际读回来的值」，不是「我刚设的值」
        label = LIVE_TOGGLE_LABELS.get(key)
        if label:
            self._confirm_state(label, lambda: bool(self._read_live_value(key)), bool(value))


    def _sync_chat_platform(self) -> None:
        """切平台时，控制台的两栏记事本和对话悬浮窗都要换成新平台的内容。

        2026-11-07 修两件事：
        1. 以前遍历的是 chat_mic_view / chat_live_view，这两个属性控制台里根本不存在
           （真实存储是 console_layout 的 self.chat_views[channel]），getattr 全返回 None，
           等于从上线起就没同步过任何一次；
        2. 以前单平台给空串（不筛），现在统一按当前平台筛——
           历史记录没有 platform 字段，由 platform_allows 放行，不会把旧消息筛空。
        """
        for view in (getattr(self, "chat_views", {}) or {}).values():
            if view is not None and hasattr(view, "set_platform"):
                try:
                    view.set_platform(self._live_platform)
                except Exception:
                    pass
        for window in (getattr(self, "_chat_windows", {}) or {}).values():
            if window is not None:
                try:
                    window.set_platform(self._live_platform)
                except Exception:
                    pass


    def _toggle_live_platform(self) -> None:
        """切到另一个平台：双平台时只切看哪套设置，单平台时连直播源一起切。"""
        self._live_platform = "bilibili" if self._live_platform == "douyin" else "douyin"
        if self._live_mode != "both":
            target = self._live_platform
            name = "B站" if target == "bilibili" else "抖音"
            self._set_status("正在切到 %s…" % name)

            def call():
                return post_json(state.QUEUE + "/live/source", {"mode": target})

            def done(result, error):
                if error is not None:
                    self._set_status("切换失败：%s" % str(error)[:40])
                    return
                if not (result or {}).get("ok"):
                    self._set_status("切换失败：%s" % ((result or {}).get("error") or "中台没接受"))
                    return
                self._live_mode = target
                self._set_status("已切换到 %s" % name)

            self._run_bg(call, done)
        else:
            self._set_status("当前查看：%s 的直播设置（两边共用）"
                             % ("B站" if self._live_platform == "bilibili" else "抖音"))
        self._apply_live_platform()
        # 悬浮窗/记事本要立刻跟着换平台，不能等下一次模式轮询
        self._sync_chat_platform()


    def _save_pos(self) -> None:
        pos = self.pos()
        save_window_pos(pos.x(), pos.y())


    def _sync_cost_enabled(self, enabled: bool) -> None:
        """唱歌费用跟着「唱歌礼物」开关走：关着只禁用，保留已设置的费用。

        2026-11-08 实测：礼物关着时这排按钮点了完全没反应，界面上没有任何解释，
        用户会以为按钮坏了。提示放进行标题，不额外占高度——单独加一行会把窗口撑高，
        底部按钮被顶出 1080p 屏幕（实测窗口从 1024 涨到 1164）。
        """
        tip = ("" if enabled
               else "唱歌费用需要先打开「唱歌礼物」，否则这排按钮是禁用的")
        for widget in getattr(self, "_cost_widgets", ()):
            widget.setEnabled(bool(enabled))
            widget.setToolTip(tip)
        name = getattr(self, "live_cost_name", None)
        if name is not None:
            labels = LIVE_PLATFORM_LABELS.get(getattr(self, "_live_platform", "douyin"),
                                              LIVE_PLATFORM_LABELS["douyin"])
            name.setText(labels["cost"])
            name.setToolTip("" if enabled else tip)


    def set_commentary(self, on: bool) -> None:
        """游戏解说开关：关掉后游戏模式选不了，也不解说不出声。

        打开时顺手把解说需要的四项能力拉起来（读麦克风/语音回复/电脑声音/屏幕识别），
        不然解说出不了声、也听不见主播说话。
        """
        on = bool(on)
        self._sync_commentary_enabled(on)
        if on:
            # 不信任按钮的显示状态：以真实设置为准，四项一律拉一遍（重复调用无副作用）。
            # 以前判断 isChecked()，按钮状态和设置不同步时会「看着开了其实没开」（2026-11-09 点测发现）
            for toggle, handler in ((self.mic_enabled, self.set_mic_enabled),
                                    (self.reply_voice, self.set_reply_voice),
                                    (self.desktop_listen, self.set_desktop_enabled),
                                    (self.screen_vision, self.set_screen_vision)):
                toggle.setChecked(True)
                handler(True)
        def call():
            return post_json(state.QUEUE + "/game/commentary", {"on": on})

        def done(result, error):
            if error is not None or not (result or {}).get("ok"):
                reason = error if error is not None else ((result or {}).get("error") or "中台没接受")
                self._set_status(f"游戏解说开关没生效：{reason}")
                log_action("游戏解说", False, str(reason))
                return
            log_action("游戏解说，设为%s" % ("开" if on else "关"), True)
            try:
                settings.set("commentary.enabled", on)
            except Exception as error2:  # noqa: BLE001 - 注册表写失败不影响开关本身
                log.warning(f"游戏解说写入设置注册表失败：{error2}")
            # 读回中台真实状态写状态栏，别只改按钮
            self._confirm_state("游戏解说",
                                lambda: bool((get_json(state.QUEUE + "/game/commentary") or {}).get("on")),
                                on)

        self._run_bg(call, done)


    def _sync_commentary_enabled(self, enabled: bool) -> None:
        """淡化游戏模式，逻辑和唱歌费用一致：禁用 + 浅灰字。"""
        for widget in getattr(self, "_commentary_widgets", ()):
            widget.setEnabled(bool(enabled))


    def _toggle_row(self, text, switch):
        row = QHBoxLayout()
        row.addWidget(QLabel(text))
        row.addStretch(1)
        cell = QWidget()
        cell.setFixedWidth(120)
        cell_layout = QHBoxLayout(cell)
        cell_layout.setContentsMargins(0, 0, 0, 0)
        cell_layout.addStretch(1)
        cell_layout.addWidget(switch)
        row.addWidget(cell)
        return row


    def _set_status(self, text):
        """写一条动作消息进状态栏；级别由 StatusBar 按关键字自动判断。"""
        show = getattr(self.status, "show_action", None)
        if callable(show):
            show(text)
        else:                      # 兜底：万一还是普通 QLabel
            self.status.setText(text)
        self._status_at = time.time()


class PlatformMixin:
    """PlatformMixin（P7 拆出来的方法组）。"""

    def change_cost(self, delta):
        low, high, _step = settings.NUMERIC_BOUNDS["song.cost"]
        value = max(low, min(high, int(settings.get("song.cost") or low) + delta))
        settings.set("song.cost", value)
        stepper = getattr(self, "live_cost_stepper", None)
        if stepper is not None:
            stepper.set_value(value)
        else:
            self.cost_label.setText(str(value))


    def _initial_live_platform(self):
        """按当前直播模式决定先显示哪个平台：只 B站就显示 B站，其余先显示抖音。"""
        try:
            info = get_json(state.QUEUE + "/live/source") or {}
        except Exception:
            info = {}
        mode = str(info.get("mode") or "douyin")
        platform = "bilibili" if mode == "bilibili" else "douyin"
        return platform, mode


    def _current_platform_values(self) -> dict:
        """当前生效的直播设置（settings.json 一份，两个平台共用）。"""
        return {key: settings.get(path) for key, path in LIVE_SETTING_KEYS.items()}


    def _read_live_value(self, key: str):
        """从磁盘读回设置：这才是适配器真正会读到的值（settings.json 一份）。"""
        return settings.get(LIVE_SETTING_KEYS.get(key, key))


    def _on_require_gift(self, on: bool) -> None:
        self._save_live_value("require_gift", bool(on))
        self._sync_cost_enabled(bool(on))


    def _on_gift_voice(self, on: bool) -> None:
        """礼物感谢发语音：拨动立即写 settings.json，插件每条礼物都现读。"""
        on = bool(on)
        try:
            settings.set("gift.thanks_voice", on)
        except Exception as error:
            self.gift_voice.setChecked(bool(settings.get("gift.thanks_voice")))
            self._set_status(f"礼物语音开关没生效：{error}")
            return
        self._confirm_state("礼物感谢发语音",
                            lambda: bool(settings.get("gift.thanks_voice")), on)


    def _change_live_cost(self, delta: int) -> None:
        current = int(self._current_platform_values().get("song_cost", 10))
        low, high, _step = settings.NUMERIC_BOUNDS["song.cost"]
        value = max(low, min(high, current + int(delta)))
        self._save_live_value("song_cost", value)
        stepper = getattr(self, "live_cost_stepper", None)
        if stepper is not None:
            stepper.set_value(value)
        else:
            self.cost_label.setText(str(value))
        self._confirm_state(self.live_cost_name.text(),
                            lambda: int(self._read_live_value("song_cost") or 0), int(value))


    def _on_live_cost_changed(self, _key: str, value) -> None:
        """主面板唱歌费用直接编辑：写回唯一设置源，并读回真实值。"""
        amount = int(value)
        self._save_live_value("song_cost", amount)
        self._confirm_state(self.live_cost_name.text(),
                            lambda: int(self._read_live_value("song_cost") or 0), amount)


    def _live_cost_invalid(self, message: str) -> None:
        self._set_status("唱歌费用：" + str(message))


    def _apply_live_platform(self) -> None:
        """把当前平台的值刷到控件上，标签也跟着换。"""
        values = self._current_platform_values()
        self.welcome_on.setChecked(bool(values.get("welcome", True)))
        self.gift_on.setChecked(bool(values.get("gift", True)))
        self.follow_on.setChecked(bool(values.get("follow", True)))
        self.require_gift.setChecked(bool(values.get("require_gift", True)))
        self.moderator_free.setChecked(bool(values.get("moderator_free", True)))
        cost = int(values.get("song_cost", 10))
        stepper = getattr(self, "live_cost_stepper", None)
        if stepper is not None:
            stepper.set_value(cost)
        else:
            self.cost_label.setText(str(cost))
        labels = LIVE_PLATFORM_LABELS.get(self._live_platform, LIVE_PLATFORM_LABELS["douyin"])
        self.live_cost_name.setText(labels["cost"])
        self.live_mod_name.setText(labels["mod"])
        self._sync_cost_enabled(bool(values.get("require_gift", True)))
        # 悬浮窗跟着换平台放在 _sync_chat_platform 里统一做（它会清空重读内容），这里不重复
        if hasattr(self, "live_platform_btn"):
            self.live_title_label.setText("直播设置 · 两边共用")
            if self._live_mode == "both":
                # 只有双平台同时播才给切换入口；单平台显示图标容易误点，还可能把源切走
                target = "B站" if self._live_platform == "douyin" else "抖音"
                self.live_platform_btn.setText("")
                icon_color = state.tokens()["text"]
                self.live_platform_btn.setIcon(bilibili_icon(icon_color, 16)
                                               if self._live_platform == "bilibili"
                                               else douyin_icon(icon_color, 16))
                self.live_platform_btn.setIconSize(QSize(16, 16))
                self.live_platform_btn.setFixedSize(22, 22)
                self.live_platform_btn.setToolTip("当前是%s，点一下切到%s" % (labels["name"], target))
                self.live_platform_btn.show()
            else:
                self.live_platform_btn.hide()


    def ask_cookie(self):
        """弹登录卡片，返回用户粘的 cookie。"""
        dialog = CookieDialog(self)
        try:
            accepted = dialog.exec() == QDialog.Accepted
            cookie = dialog.cookie
        finally:
            dialog.deleteLater()
        if accepted and cookie:
            return cookie, True
        return "", False


