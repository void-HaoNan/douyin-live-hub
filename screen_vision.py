"""长时间看屏幕的视觉模型：低频截屏 + 画面变化检测 + 智谱 GLM-4V 描述。

给桌宠和后续游戏接入用：只描述「现在屏幕上是什么」，不做点击、不改窗口。
为了长期跑不烧额度：画面没明显变化就跳过；同一画面 8 秒内不重复请求。
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "data", "screen_vision.json")
from lib import (
    game_profile,  # 按具体游戏配 ROI 和解说侧重
    stardew_bridge,  # 星露谷：读模组真实状态，不靠截图估
)

_KB_CACHE = {"kb": None}


def _stardew_kb():
    """懒加载本地星露谷知识库（首次约一秒建索引，之后常驻）。"""
    if _KB_CACHE["kb"] is None:
        import stardew_kb
        _KB_CACHE["kb"] = stardew_kb.Knowledge()
    return _KB_CACHE["kb"]
# 主用百炼的 qwen3-vl-plus（看得懂复杂游戏画面），智谱 flash 做兜底
BAILIAN_BASE = "https://ws-ri4vgl0gyzvaii3y.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
BAILIAN_MODEL = "qwen3-vl-plus"
BAILIAN_CRED = os.environ.get("PYMSS_BAILIAN_CRED") or os.path.join(
    os.path.expanduser("~"), "data", "凭据-百炼.md")
ZHIPU_BASE = "https://open.bigmodel.cn/api/paas/v4"
ZHIPU_MODEL = "glm-4v-flash"
MODEL = BAILIAN_MODEL

STATE_DATA = {
    "text": "",
    "at": 0.0,
    "enabled": False,
    "frames": 0,
    "calls": 0,
    "last_error": "",
    "game": "",
    "event": "",
}
_LOCK = threading.Lock()
_THREAD: threading.Thread | None = None
_STOP = threading.Event()
_LAST_SIG = {"sig": None, "at": 0.0}
_LAST_CALL = {"at": 0.0}
_STREAK = {"n": 0}   # 连续解说条数：越多冷却越长
# 视觉接口限流保护：被 429 就停三分钟；同一时间只放一个请求；
# 百炼 key 若是认证失败就记住，别每次先白试一遍。
#: 按供应商记退避截止时间：一次 429 不该让整套解说哑三分钟
_BACKOFF = {"until": 0.0, "bailian": 0.0, "zhipu": 0.0, "hits": 0}
#: 视觉调用每分钟上限：免费档限流很紧，问太勤只会一直 429

_CALL_BUSY = {"on": False}
_BAILIAN_BROKEN = {"on": False}


def _backing_off() -> bool:
    return time.time() < _BACKOFF["until"]


def _note_error(error, which: str = "") -> None:
    """记一次失败：429 只压该供应商 20 秒起、翻倍到 120 秒；其它错 5 秒。"""
    text = str(error)
    now = time.time()
    if "429" in text:
        _BACKOFF["hits"] = int(_BACKOFF.get("hits") or 0) + 1
        wait = min(600.0, 60.0 * (2 ** (_BACKOFF["hits"] - 1)))
    else:
        _BACKOFF["hits"] = 0
        wait = 5.0
    if which in ("bailian", "zhipu"):
        _BACKOFF[which] = now + wait
    else:
        _BACKOFF["until"] = now + wait


def _cooling(which: str) -> bool:
    """这个供应商还在退避里吗。"""
    return time.time() < float(_BACKOFF.get(which) or 0.0) or time.time() < _BACKOFF["until"]
_ROI_SIG: dict[str, tuple] = {}   # 每个 ROI 上一帧的指纹，按游戏配置算局部变化
_PREV_STATE = {"state": None}     # 桥接模式上一帧的游戏状态，用来算事件


def _bailian_key() -> str:
    """从交接凭据里读百炼 key（不明文写进代码）。"""
    try:
        import re
        with open(BAILIAN_CRED, encoding="utf-8") as handle:
            found = re.search(r"API Key：`([^`]+)`", handle.read())
        return found.group(1) if found else ""
    except Exception:
        return ""


def _api_key() -> str:
    """智谱 key 兜底用，从 AstrBot 的 provider 配置里拿。"""
    from lib import vision_key

    return vision_key.zhipu_api_key()


def screens() -> list[dict]:
    """列出屏幕：1 号是主屏，其余按系统顺序。供设置界面用。"""
    try:
        import mss
        with mss.mss() as s:
            return [{"index": i, "width": m["width"], "height": m["height"],
                     "left": m["left"], "top": m["top"]}
                    for i, m in enumerate(s.monitors) if i > 0]
    except Exception:
        return []


TARGET_FILE = os.path.join(HERE, "data", "screen_target.json")


def commentary_on() -> bool:
    """游戏解说总开关（控制台「游戏解说」）。关掉就只当普通屏幕识别，不解说也不出声。

    状态只有一个来源：设置注册表。以前读 data/commentary_on.json，和中台、控制台各存一份。
    """
    try:
        from lib import settings
        return bool(settings.get("commentary.enabled"))
    except Exception as error:  # noqa: BLE001 - 注册表读不到时按开处理，保持旧行为
        print(f"[screen_vision] 读解说开关失败，按开处理：{error}", file=sys.stderr)
        return True
def capture_target() -> str:
    """读识别范围：all / 1 / 2 …；单独存一个文件。

    默认「1」＝主显示器。以前默认 all，抓的是两块屏拼起来的虚拟桌面，
    画面又宽又乱，模型也分不清在看哪块。
    """
    try:
        with open(TARGET_FILE, encoding="utf-8-sig") as handle:
            return str((json.load(handle) or {}).get("screen") or "1")
    except Exception:
        return "1"


def set_target(value: str) -> str:
    value = str(value or "all").strip() or "all"
    os.makedirs(os.path.dirname(TARGET_FILE), exist_ok=True)
    with open(TARGET_FILE, "w", encoding="utf-8") as handle:
        json.dump({"screen": value}, handle, ensure_ascii=False)
    return value


def _grab_plain():
    """按设置抓普通屏幕（不走游戏窗口）。"""
    target = capture_target()
    try:
        import mss
        from PIL import Image
        with mss.mss() as s:
            monitors = s.monitors
            if target.isdigit() and 0 < int(target) < len(monitors):
                shot = s.grab(monitors[int(target)])
            elif target == "all" or len(monitors) <= 1:
                shot = s.grab(monitors[0])      # 明确选了「两块」才拼整个虚拟桌面
            else:
                shot = s.grab(monitors[1])      # 其余情况一律主显示器
            return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    except Exception:
        from PIL import ImageGrab
        return ImageGrab.grab(all_screens=False)


def _grab():
    # 统一抓「设置里选的那块屏幕」，不再单独抓游戏窗口。
    # 以前解说开着就去抓游戏窗口，但主播经常把工作窗口挡在游戏前面、来回切换，
    # 抓窗口要么抓到别的、要么直接抓不到（2026-11-10 用户明确要求改成抓屏幕）。
    return _grab_plain()


def _small(image, width: int = 1280):
    """抓完马上缩到 1280 宽，后面算指纹、转 JPEG 都用这张小图。

    全屏 4480x1600 一帧三十多兆，一秒一帧会跟麦克风线程抢 GIL 和内存，
    表现出来的就是说话时识别卡顿、日志断断续续。
    """
    if image.width <= width:
        return image
    return image.resize((width, max(1, int(image.height * width / image.width))))


def _signature(image) -> tuple:
    """缩到 64x36 灰度做指纹：比 32x18 细一档，一秒一帧也能看出画面在动。"""
    small = image.convert("L").resize((64, 36))
    return tuple(small.getdata())


def _diff(a: tuple, b: tuple) -> float:
    if not a or not b or len(a) != len(b):
        return 1.0
    total = sum(abs(x - y) for x, y in zip(a, b))
    return total / (len(a) * 255.0)


def game_kb_enabled() -> bool:
    """游戏资料（知识库、游戏状态）能不能查。

    默认受「游戏解说」开关门控：解说关着就一律不查，退化成桌宠 + 语音聊天。
    把功能开关 `game.kb_gate` 关掉可以绕过这层门控（排查用，等价于回到老行为）。
    """
    try:
        from lib import features
        if not features.on("game.kb_gate"):
            return True
    except Exception:  # noqa: BLE001 - 开关读不到就按默认门控走
        pass
    return commentary_on()


def _persona_rules() -> str:
    """大肥鱼人设摘要 + 说话硬规则；读不到就返回空串（不影响原有提示词）。"""
    try:
        from lib import persona

        return persona.rules()
    except Exception:  # noqa: BLE001 - 人设读不到也要能解说
        return ""


def _vision_prompt(event: str = "", state: dict | None = None) -> str:
    # 只有「解说开着 + 门控允许」才走游戏解说提示词；关着就是普通屏幕描述，不许套游戏口吻
    profile = game_profile.current() if game_kb_enabled() else None
    if not profile:
        return ("这是主播电脑的实时屏幕。用两三句中文说清楚现在在做什么："
                "如果在玩游戏，说出游戏名和画面里的关键信息（血条、敌人、关卡、结算、菜单）；"
                "如果在聊天或办公，说清窗口和正在处理的内容。只描述看到的东西，不要建议。")
    focus = str(profile.get("commentary") or "")
    facts = stardew_bridge.summary(state) if state else ""
    kb_facts = ""
    if facts and str(profile.get("id")) == "stardew":
        try:
            kb_facts = _stardew_kb().context_for(state, event, 2)
        except Exception:
            kb_facts = ""
    if facts:
        event_line = ("这半秒发生的：" + event + "。") if event else ""
        extra = ("【相关资料，可用来补充价格、菜谱、村民喜好；是英文原文，用中文说出来】"
                 + kb_facts + "\n") if kb_facts else ""
        return (
            "%s\n"
            "你正在玩《%s》，一边玩一边跟观众随口念叨一句。\n"
            "用第一人称说自己看到和想到的，不要叫自己「主播」，不要提「解说」，"
            "不要描述自己正在说话这件事。\n"
            "【游戏真实数据，只能信这个】%s。%s\n"
            "%s"
            "【硬规则】先看画面：画面里如果不是这款游戏（被别的窗口挡住了、或者根本没开），"
            "就按画面看到的说，不许硬套游戏数据；画面确实是这款游戏时，"
            "时间、季节、天气、地点、体力、金币必须和数据一致，"
            "天气没把握就别提，提了就必须和数据一致；"
            "不要提没出现的鱼、矿物、村民或季节。\n"
            "【怎么说】一句话，二十到四十个字，口语，像熟人坐旁边聊天；"
            "不要用「大家好」这类开场，不要堆感叹号，不要列表，"
            "不要教主播怎么打，不要重复上一句。"
            % (_persona_rules(), profile.get("name") or "游戏", facts, event_line, extra)
        )
    hint = ("刚刚「%s」这块有明显变化，重点看这里。" % event) if event else ""
    return (_persona_rules() + "\n"
            "你正在玩《%s》。%s"
            "用第一人称说一句自己这会儿看到、或者心里想的，二十到四十个字，"
            "像一边玩一边跟观众念叨：具体讲画面里正在发生的事，优先说：%s。"
            "不要叫自己「主播」，不要用「解说」这类词，不要描述自己正在说话，"
            "不要念菜单，不要教自己怎么打，不要重复上一句，不要用列表。"
            % (profile.get("name") or "游戏", hint, focus))


def _post_vision(base: str, model: str, key: str, encoded: str, prompt: str,
                 max_tokens: int = 200, temperature: float | None = None) -> str:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + encoded}},
            {"type": "text", "text": prompt},
        ]}],
        "max_tokens": max_tokens,
    }
    if temperature is not None:
        payload["temperature"] = temperature
    request = urllib.request.Request(
        base + "/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=45) as response:
        data = json.loads(response.read().decode())
    return (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()


def _vision_conf() -> dict:
    """读 data/vision.json：{"provider","base","model","key","key_file"}。

    没配置就返回空 dict，调用方继续用原来的智谱/百炼逻辑。
    """
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "vision.json")
    try:
        with open(path, encoding="utf-8-sig") as handle:
            data = json.load(handle) or {}
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    key = str(data.get("key") or "").strip()
    if not key and data.get("key_file"):
        try:
            with open(str(data["key_file"]), encoding="utf-8-sig") as handle:
                key = handle.read().strip().splitlines()[0].strip()
        except (OSError, IndexError):
            key = ""
    if not key or not data.get("base") or not data.get("model"):
        # data/vision.json 没配（或没 key）时，回退到设置页「识图接口地址/Key/模型名（自填）」。
        # 否则用户在设置里填了 key，识图工具还是报「没有可用的视觉模型 key」
        # （2026-11-10 用户反馈：调用识图工具报错）。
        try:
            from lib import settings as _settings

            s_key = str(_settings.get("account.vision_key") or "").strip()
            s_base = str(_settings.get("account.vision_base") or "").strip()
            s_model = str(_settings.get("account.vision_model") or "").strip()
            if s_key and s_base and s_model:
                return {"provider": "custom", "base": s_base.rstrip("/"),
                        "model": s_model, "key": s_key}
        except Exception:  # noqa: BLE001, S110 - 设置读不到就按原来的逻辑走
            pass
        return {}
    return {"provider": str(data.get("provider") or "custom"),
            "base": str(data["base"]).rstrip("/"),
            "model": str(data["model"]),
            "key": key}


def _describe_with_conf(conf: dict, encoded: str, prompt: str, cap: int,
                        temperature) -> str:
    """用配置里的供应商跑一次识别。"""
    return _post_vision(conf["base"], conf["model"], conf["key"], encoded, prompt,
                        max_tokens=cap, temperature=temperature)

def _describe(image, key: str, event: str = "", state: dict | None = None) -> str:
    if _backing_off() or _CALL_BUSY["on"]:
        return ""                       # 正在退避，或上一次还没回来
    _CALL_BUSY["on"] = True
    try:
        prompt = _vision_prompt(event, state)
        buffer = io.BytesIO()
        image.convert("RGB").resize((768, int(image.height * 768 / max(1, image.width)))).save(
            buffer, format="JPEG", quality=70
        )
        encoded = base64.b64encode(buffer.getvalue()).decode()
        commentary = bool(game_profile.current() and state)
        cap = 90 if commentary else 200
        temp = 0.5 if commentary else None
        conf = _vision_conf()
        if conf:
            try:
                text = _describe_with_conf(conf, encoded, prompt, cap, temp)
                if text:
                    return text
            except Exception as error:  # noqa: BLE001 - 配置的接口失败就退回原来的
                _note_error(error)
                print(f"[屏幕视觉] 自定义识图接口失败，退回默认：{str(error)[:80]}",
                      file=sys.stderr)
        bailian = _bailian_key()
        if bailian and not _BAILIAN_BROKEN["on"] and not _cooling("bailian"):
            try:
                text = _post_vision(BAILIAN_BASE, BAILIAN_MODEL, bailian, encoded, prompt,
                                    max_tokens=cap, temperature=temp)
                if text:
                    return text
            except Exception as error:
                if "401" in str(error) or "403" in str(error):
                    _BAILIAN_BROKEN["on"] = True   # key 失效，后面别再白试
                else:
                    _note_error(error, "bailian")
        if _cooling("zhipu"):
            return ""
        return _post_vision(ZHIPU_BASE, ZHIPU_MODEL, key, encoded, prompt,
                            max_tokens=cap, temperature=temp)
    except Exception as error:
        _note_error(error)
        raise
    finally:
        _CALL_BUSY["on"] = False


def _publish(text: str, error: str = "") -> None:
    with _LOCK:
        STATE_DATA["text"] = text or STATE_DATA["text"]
        STATE_DATA["at"] = time.time() if text else STATE_DATA["at"]
        STATE_DATA["last_error"] = error
        try:
            os.makedirs(os.path.dirname(STATE), exist_ok=True)
            with open(STATE, "w", encoding="utf-8") as handle:
                json.dump(STATE_DATA, handle, ensure_ascii=False)
        except OSError:
            pass


def snapshot() -> dict:
    with _LOCK:
        return dict(STATE_DATA)


def _call_and_publish(image, key: str, sig, printer, event: str = "", state: dict | None = None) -> None:
    """在线程里跑一次识别，别堵住一帧一秒的采样。"""
    if _backing_off():
        return
    try:
        text = _describe(image, key, event, state)
    except Exception as error:
        _publish("", str(error)[:80])
        printer(f"[屏幕视觉] 识别失败：{str(error)[:60]}")
        return
    if not text or text == STATE_DATA.get("text"):
        return                                  # 同一句不重复念
    STATE_DATA["calls"] += 1
    STATE_DATA["game"] = game_profile.selected() if commentary_on() else ""
    STATE_DATA["event"] = event
    _publish(text)
    printer(f"[屏幕视觉] {text[:60]}")
    # 2026-11-14：描述只写进上下文，不再自己念出来。
    # 说话时机统一交给「主动发言间隔 + 对话链路」，屏幕只当素材源。


def _app_title() -> str:
    """当前前台窗口标题（毫秒级，不花模型额度）。

    模型描述要 2–4 秒才回来，而「主播现在在用哪个软件」这件事本地就能立刻拿到，
    放进状态后，上下文里可以有一份永不过期的快路信息。
    """
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        handle = user32.GetForegroundWindow()
        if not handle:
            return ""
        length = user32.GetWindowTextLengthW(handle)
        buffer = ctypes.create_unicode_buffer(max(1, length + 1))
        user32.GetWindowTextW(handle, buffer, len(buffer))
        return buffer.value.strip()[:80]
    except Exception:  # noqa: BLE001 - 读不到标题不影响识别
        return ""


def _roi_watch(image):
    """按当前游戏的 ROI 做快信号差分，返回 (变化最大的区域名, 是否值得触发)。

    血条掉、弹药变、击杀提示刷新、物品栏切换，这些局部变化比整屏平均灵敏得多，
    而且纯本地计算，不花模型调用。
    """
    rois = game_profile.rois_abs(image.width, image.height)
    if not rois:
        return "", False
    best = ("", 0.0)
    for roi in rois:
        try:
            x, y, w, h = roi["box"]
            sig = _signature(image.crop((x, y, x + w, y + h)))
        except Exception:
            continue
        prev = _ROI_SIG.get(roi["id"])
        _ROI_SIG[roi["id"]] = sig
        if prev is None:
            continue
        diff = _diff(sig, prev)
        if diff > best[1]:
            best = (roi["name"], diff)
    return best[0], best[1] > 0.035


# 普通屏幕识别（没开游戏解说）频率放低：8 秒采一帧、同一画面最快 60 秒问一次模型，
# 省额度也省 CPU；游戏解说才用原来的快节奏。
IDLE_INTERVAL = 2.5
# 同一画面的重问间隔：以前写死 60 秒，导致上下文里的屏幕描述最多能旧 60 秒，
# 回复时用的是旧画面（2026-11-12 反馈「延迟感重」）。改由设置 screen.reask_seconds 控制。
IDLE_COOLDOWN = 20.0


# ---- 解说节奏（2026-11-05 优化：从「有变化就说」改成有节奏的判断） ----
BIG_CHANGE = 0.06          # 画面变化超过这么多，算「大事」：换场景、开菜单、跳结算
HOT_EVENT_WORDS = ("战斗", "受伤", "血量", "生命", "击杀", "击败", "结算", "胜利", "失败",
                   "升级", "获得", "收获", "钓到", "挖到", "开矿", "节日", "下雨", "生病",
                   "生日", "结婚", "出货", "卖出", "金币")
BASE_COOLDOWN = 3.0        # 第一句之后歇多久（设置项可覆盖）
MAX_COOLDOWN = 18.0        # 连着说时最长歇多久（再快就成复读机了）
QUIET_RESET = 45.0         # 安静这么久之后，节奏回到最快


def is_hot_event(event: str) -> bool:
    """事件里有没有「值得立刻说」的词。"""
    text = str(event or "")
    return any(word in text for word in HOT_EVENT_WORDS)


def _pace() -> float:
    try:
        from lib import speech_pace

        return speech_pace.factor()
    except Exception:  # noqa: BLE001 - 读不到按正常
        return 1.0


def _commentary_gap() -> float:
    """解说间隔基准：设置里填的秒数，最少 2 秒，读不到用默认 3 秒。"""
    try:
        from lib import settings

        base = float(settings.get("screen.commentary_interval") or BASE_COOLDOWN)
        return max(2.0, base * _pace())
    except Exception:  # noqa: BLE001 - 读不到就用默认值
        return BASE_COOLDOWN


def next_cooldown(streak: int, quiet_for: float, pace: float = 1.0) -> float:
    """说完一句之后隔多久再说：连续说就递增，安静一会儿回落。

    pace 是观众活跃度给的倍数：安静 0.6（说得勤）、热闹 1.8（让位给互动）。
    """
    pace = max(0.3, min(3.0, float(pace or 1.0)))
    if quiet_for >= QUIET_RESET:
        streak = 0
    return min(MAX_COOLDOWN * pace, _commentary_gap() * pace * (1.6 ** max(0, int(streak))))


def decide(changed: float, event: str, since_last: float, streak: int,
           pace: float = 1.0) -> bool:
    """这一拍要不要开口。

    - 热门事件（打怪/结算/收获）优先：冷却只要过了一半就说；
    - 大变化（换场景、跳结算）：同样放宽到一半冷却；
    - 小变化：必须等满冷却，而且连续说了三条之后就只在有事件时才说。
    """
    pace = max(0.3, min(3.0, float(pace or 1.0)))
    base = _commentary_gap() * pace
    hot = is_hot_event(event)
    if since_last < base:
        return False                       # 刚说完，至少歇满基础冷却
    big = float(changed) >= BIG_CHANGE
    relaxed = since_last >= base * 1.6
    if hot:
        return True
    if big:
        return relaxed or since_last >= base * 2
    if streak >= 3 and not event:
        return since_last >= MAX_COOLDOWN * pace   # 连着说了三条又没事件：等久一点
    return relaxed


def _loop(interval: float, printer) -> None:
    key = _api_key()
    if not key and not _bailian_key() and not _vision_conf():
        _publish("", "没有可用的视觉模型 key")
        printer("[屏幕视觉] 没有可用的视觉模型 key，先不启动")
        return
    STATE_DATA["enabled"] = True
    profile = game_profile.current()
    if profile:
        STATE_DATA["game"] = str(profile.get("id"))
        printer(f"[屏幕视觉] 游戏模式：{profile.get('name')}，按 ROI 事件触发解说")
    else:
        printer(f"[屏幕视觉] 已启动：普通识别每 {max(float(interval), IDLE_INTERVAL):.0f} 秒采一帧，"
                f"同一画面最快 {IDLE_COOLDOWN:.0f} 秒问一次模型")
    while not _STOP.is_set():
        commentary = commentary_on()
        # 解说关着就按普通识别处理：不认游戏配置，节奏放慢
        prof_now = game_profile.current() if commentary else None
        # 2026-11-14：不再区分「解说/普通」两套节奏，统一按设置里的截屏间隔采一帧。
        # 采样只做哈希差分（不花钱），拍得密才能及时刷新屏幕描述。
        wait = float(interval)
        try:
            raw = _grab()
            if raw is None:
                # 游戏不在前台（或没开）：这一拍跳过，别截到别的软件上去解说。
                # 状态里留一句原因，否则界面上就是「什么都没发生」，分不清是坏了还是在等。
                _publish("", "游戏不在前台或没开，先不解说")
                _STOP.wait(wait)
                continue
            image = _small(raw)
            STATE_DATA["frames"] += 1
            STATE_DATA["app"] = _app_title()
            STATE_DATA["checked_at"] = time.time()
            sig = _signature(image)
            prof = prof_now
            # 描述刷新间隔：直接用设置里的「描述刷新间隔」（原解说冷却），最少 2 秒
            cooldown = _commentary_gap()
            changed = _diff(sig, _LAST_SIG["sig"]) > 0.012
            state = None
            event_name = ""
            trigger = changed
            if prof and str(prof.get("source") or "") == "bridge":
                # 星露谷：优先用模组的真实状态，精确且零成本；模组没在写再退回 ROI
                state = stardew_bridge.read()
                if state:
                    event_list = stardew_bridge.events(_PREV_STATE["state"], state)
                    _PREV_STATE["state"] = state
                    STATE_DATA["game"] = str(prof.get("id"))
                    if event_list:
                        event_name = "；".join(event_list)
                        trigger = True
                    else:
                        trigger = changed
                else:
                    event_name, event_hit = _roi_watch(image)
                    trigger = event_hit or changed
            elif prof:
                event_name, event_hit = _roi_watch(image)
                trigger = event_hit or changed
            since_last = time.time() - _LAST_CALL["at"]
            try:
                import viewer_activity
                pace = viewer_activity.pace()
            except Exception:  # noqa: BLE001 - 读不到活跃度就按正常节奏
                pace = 1.0
            if since_last >= QUIET_RESET:
                _STREAK["n"] = 0        # 安静够久，节奏回到最快
            # 2026-11-14：不再用 decide() 那套「解说节奏」（热词/连说递增）判断要不要说。
            # 现在只判断「要不要刷新屏幕描述」：画面/事件有变化，且过了刷新间隔。
            speak_now = bool(trigger) and since_last >= cooldown
            if speak_now:
                # 模型调用放到线程里，别堵住采样：qwen 一次要两三秒。
                _LAST_SIG["sig"] = sig
                _LAST_CALL["at"] = time.time()
                threading.Thread(target=_call_and_publish,
                                 args=(image, key, sig, printer, event_name, state),
                                 daemon=True).start()
        except Exception as error:
            _publish("", str(error)[:160])
            printer(f"[屏幕视觉] 失败：{str(error)[:120]}")
        _STOP.wait(wait)


def look(printer=print) -> str:
    """按需看一眼屏幕：只在模型需要理解上下文时调用，不常驻截屏。"""
    key = _api_key()
    if _backing_off():
        return ""
    # 智谱没有 key 不代表没得用：设置页「识图接口地址/Key/模型名（自填）」也是配置来源。
    # 以前这里只认智谱 key，用户在设置里填了也一直返回空，识图工具就报「没看清屏幕」。
    if not key and not _vision_conf():
        return ""
    try:
        image = _grab()
        if image is None:
            # 游戏模式选着、但游戏没在前台：按需看屏不该直接放弃，退回普通截屏
            image = _grab_plain()
        if image is None:
            return ""            # 连普通截屏都拿不到，按设计不拍
        text = _describe(image, key)
    except Exception as error:
        printer(f"[屏幕视觉] 看一眼失败：{str(error)[:120]}")
        return ""
    if text:
        STATE_DATA["calls"] += 1
        _publish(text)
        printer(f"[屏幕视觉] 按需看屏：{text[:60]}")
    return text


def start(interval: float = 3.0, printer=print) -> None:
    global _THREAD
    if _THREAD and _THREAD.is_alive():
        return
    _STOP.clear()
    _THREAD = threading.Thread(target=_loop, args=(max(0.5, interval), printer), daemon=True)
    _THREAD.start()


def stop() -> None:
    _STOP.set()
