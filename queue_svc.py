"""点歌队列与播放：一次只唱一首，按手动、模式和等待时间公平排序。

这里管「轮到谁、怎么出成品、怎么放、放的时候音量怎么走」：
- 队列：submit / 恢复待播队列 / 点歌优先级（见 privilege.py）；
- 翻唱：后台预渲染下一首（调中间层 /convert），当前这首继续放，就绪后切歌；
  失败退回原曲，不让直播间干等；
- 播放：ffplay，支持 -ss 断点续播、暂停/继续、跳过；
- 音量：只改 ffplay 进程（pycaw），说话时 duck 压低音乐并淡入淡出，响度归一化在 loudness.py。

HTTP 路由不在这里，由 hub.py 注册后调用本模块的函数。
"""

from __future__ import annotations

import asyncio
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.request

import config
import song_bridge
import song_cache
from lib import game_mode, notice_bus, song_limits
from lib import policy as bubble
from lib.identity import media_key, new_id
from lib.song_ledger import SongLedger
from logger import get_logger

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
STATE = os.path.join(HERE, "data", "queue_state.json")
CFG = config.load()
MW = CFG.get("chorus_mw", "http://127.0.0.1:3333")
MODEL = "安可CN_可爱.pth"
#: 翻唱片段的时长（秒）。2026-11-15 用户要求从 45 改成 60（唱满一分钟）。
#: 想临时改不用动代码：在 data/config.json 里加 "chorus_seconds": 30。
CHORUS_SECONDS = int(CFG.get("chorus_seconds") or 60)
#: 待播队列的保质期：重启时超过这个时间的点歌不再恢复（小时数按直播节奏拍的）
MAX_QUEUE_AGE = 6 * 3600.0
_LEDGER = None


def ledger():
    global _LEDGER
    if _LEDGER is None:
        _LEDGER = SongLedger(os.path.join(HERE, "data", "live_state.db"))
    return _LEDGER


_lock = threading.Lock()
_queue: list[dict] = []
_current: dict | None = None
_seq = 0

#: 拿不到直链时的等待开关。以前是 time.sleep(10)，把整个 worker 睡死——
#: 主播在这 10 秒里点的新歌只能排在后面，表现为「点了没反应」（2026-11-11 实测 10.75 秒）。
#: 现在谁点歌/切歌就 set() 把 worker 叫醒，醒来把那首放回队尾接着重试。
_WAKE = threading.Event()

#: 拿不到直链的失败登记：key -> 失败时刻。冷却期内不再「自动重选」这首。
#: 2026-11-12 用户实测：点了一首下载不了的歌，播放器直接卡死。
#: 日志显示《下一篇章》「5 次都拿不到直链，跳过」之后，背景歌单立刻又选它，
#: 计数从头再来，于是无限循环；同时队列去重失效（重试期间这首歌既不在
#: _current 也不在 _queue），两路重试并行，听起来就是彻底卡死。
_FAIL_COOLDOWN = 20 * 60.0
_FAILED: dict[str, float] = {}

#: 正在等直链重试的歌（key）。让 submit 的「同一首不重复排」把这段空窗也算上。
_RETRYING: set[str] = set()

#: 给面板状态栏用的一句话提示（直链解析失败、跳过等）。控制台轮询 /state 取走。
#: id 递增，界面只对新的 id 弹一次，避免每轮刷新都重复显示。
NOTICE: dict = {"id": 0, "text": "", "at": 0.0}


def mark_failed(song: str, song_id: str = "") -> None:
    """记一次「这首拿不到直链」，冷却期内歌单不再自动选它。"""
    key = str(song_id or "") or _song_key(song)
    if key:
        _FAILED[key] = time.time()


def recently_failed(song: str, song_id: str = "") -> bool:
    """这首歌是不是刚失败过（冷却期内）。"""
    keys = [k for k in (str(song_id or ""), _song_key(song)) if k]
    now = time.time()
    for key in keys:
        at = _FAILED.get(key)
        if at and now - at < _FAIL_COOLDOWN:
            return True
    return False


def _wake() -> None:
    """叫醒正在等重试的 worker（点歌/切歌/插播都调它）。"""
    _WAKE.set()


def _set_notice(text: str) -> None:
    """记一条给面板看的提示。只保留最新一条，带递增 id 供界面去重。"""
    NOTICE.update({"id": int(NOTICE.get("id") or 0) + 1,
                   "text": str(text or "")[:120], "at": time.time()})


def public_notice() -> dict:
    return dict(NOTICE)


def _netease_login_state() -> bool | None:
    """网易云登录态：True 已登录 / False 没登录或 cookie 过期 / None 判断不了。"""
    try:
        from lib import netease_auth

        return netease_auth.logged_in(timeout=1.5)
    except Exception:  # noqa: BLE001 - 判断不了就别下结论
        return None


def _netease_api_up() -> bool:
    """网易云接口（默认 3003）在不在。

    首次安装最常见的一种「没直链」其实是接口没装/没起来，跟这首歌本身无关
    （2026-11-11 用户实装时遇到）。分不清时按「正常」处理，别把真错误说成接口没起。
    """
    try:
        from urllib.parse import urlparse

        from lib import service_health

        raw = str(config.load().get("netease_api") or "http://127.0.0.1:3003")
        port = urlparse(raw).port or 3003
        return service_health.port_alive(port, timeout=0.5)
    except Exception:  # noqa: BLE001 - 探不动就当它是好的
        return True


_restoring = {"on": False}
_resume = {"song": "", "song_id": "", "mode": "", "source": "", "path": "",
           "duration": 0.0, "elapsed": 0.0, "at": 0.0}


def _song_key(name: str, song_id: str = "", platform: str = "", artist: str = "") -> str:
    value = str(name or "")
    value = value.replace("（", "(").replace("）", ")").replace("［", "[").replace("］", "]")
    value = re.sub(r"[\(\[].*?[\)\]]", "", value)
    value = re.sub(r"\s+", "", value)
    value = value.lower()
    for suffix in ("原唱", "翻唱", "伴奏", "dj版", "live版"):
        value = value.replace(suffix, "")
    return media_key(platform or "netease", song_id, value, artist)


def _drop_duplicates(keep: str = "") -> None:
    """把队列里和 keep（正在放的那首）重复的条目清掉，保留最早一条。"""
    if not keep:
        return
    current = _current or {}
    key = _song_key(keep, str(current.get("song_id") or ""),
                    str(current.get("platform") or ""), str(current.get("artist") or ""))
    seen = False
    keepers = []
    for item in _queue:
        item_key = _song_key(str(item.get("song") or ""), str(item.get("song_id") or ""),
                             str(item.get("platform") or ""), str(item.get("artist") or ""))
        if item_key == key:
            if seen:
                continue
            seen = True
        keepers.append(item)
    _queue[:] = keepers


#: 写状态文件的锁：save_state 会在播放线程（每 5 秒）、点歌线程、跳过线程里同时调用。
#: 以前直接 open("w") 全量写，两个线程撞上就可能写出半截 JSON，重启后整份队列读不回来。
_STATE_LOCK = threading.Lock()


def _state_snapshot() -> dict:
    """拿一份快照再序列化。

    调用方可能已经持有 _lock（普通 Lock，不可重入），所以这里不能再去拿它；
    对 _queue/_current 做一次拷贝，避免 json.dump 遍历时被别的线程改动。
    """
    current = _current
    items = list(_queue)
    return {"current": dict(current) if current else None,
            "queue": [dict(item) if isinstance(item, dict) else item for item in items],
            "resume": dict(_resume)}


def save_state() -> None:
    """原子写：先写 .tmp，再 os.replace，读的一方永远看到完整文件。"""
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    payload = _state_snapshot()
    with _STATE_LOCK:
        tmp = STATE + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, STATE)
        except OSError as error:
            log.warning(f"队列状态写盘失败：{str(error)[:80]}")


def load_queue() -> int:
    """启动时把上次没放完的待播队列读回来（太旧的丢掉）。

    以前只存不读：save_state 会写 queue，但启动时没人加载，所以中台每重启一次，
    观众点过的歌就静默消失（2026-11-01 一次重启丢了 9 首，看着就像「点了不放」）。

    但现在反过来：无脑全恢复，会把很久以前测试时点过的歌也捞回来。
    2026-11-10 用户听到歌单外的日语歌《ただ君に晴れ》——就是早期会话残留在
    queue_state.json 的点歌，重启后又被放了一次。超过 6 小时的一律扔掉。
    """
    global _queue, _seq
    try:
        with open(STATE, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except Exception:
        return 0
    items = data.get("queue") or []
    if not isinstance(items, list):
        return 0
    now = time.time()
    kept, dropped = [], []
    for item in items:
        if not isinstance(item, dict) or not item.get("song"):
            continue
        try:
            at = float(item.get("at") or 0)
        except (TypeError, ValueError):
            at = 0.0
        # at 缺失的多半是很老的格式，一样按过期处理
        if not at or now - at > MAX_QUEUE_AGE:
            dropped.append(item)
            continue
        kept.append(item)
    if dropped:
        log.info("启动清理 %d 首过期待播（最旧的是《%s》，%d 小时前点的）",
                 len(dropped), str(dropped[0].get("song") or "")[:24],
                 int((now - float(dropped[0].get("at") or now)) / 3600))
    with _lock:
        _queue = kept
        _seq = max((int(item.get("id") or 0) for item in _queue), default=_seq)
    for item in dropped:
        if item.get("queue_item_id"):
            ledger().release(str(item["queue_item_id"]), "queue-expired")
    ledger().reconcile(kept)
    return len(_queue)


def restore_last() -> bool:
    """重启后接着放上次那首、那个进度（24 小时内、文件还在才恢复）。"""
    global _current
    try:
        with open(STATE, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except Exception:
        return False
    r = data.get("resume") or {}
    song = str(r.get("song") or "").strip()
    path = str(r.get("path") or "")
    elapsed = float(r.get("elapsed") or 0)
    duration = float(r.get("duration") or 0)
    at = float(r.get("at") or 0)
    if not song or not path or time.time() - at > 24 * 3600:
        return False
    if not (path.startswith("http") or os.path.isfile(path)):
        return False
    if path.startswith("http") and r.get("song_id"):
        # 在线直链带签名，重启时多半已经过期：按 id 重新取一次，拿不到就别硬放
        try:
            fresh = song_bridge.resolve_stream(song, str(r.get("song_id") or ""))
            url = (fresh or {}).get("url")
            if url:
                path = url
                duration = float(fresh.get("duration") or duration)
            else:
                # 直链过期是常态（签名 URL），不算错误：安静地让背景歌单补一首
                log.info(f"上次那首《{song}》的直链过期了，直接放新的")
                return False
        except Exception as error:
            log.warning(f"恢复上次播放失败：《{song}》{str(error)[:80]}")
            return False
    if duration > 0 and elapsed > duration - 10:
        return False
    with _lock:
        _drop_duplicates(song)
    # 不写 _current：worker 看到「有当前曲目」就会去预处理、接着自己播起来。
    # 这首只放在 _restore_pending 里，current_item() 会当「已加载、暂停中」显示。
    # 2026-11-13 用户要求：启动只加载、不自动播放。
    # 不直接设 _paused=True：队列 worker 会把「暂停」当成「别放新歌」，
    # 点歌就哑了。用 _restore_pending 单独表示「这首歌加载好了，等点播放」。
    global _restore_pending
    _restore_pending = {"song": song, "path": path,
                        "duration": float(duration or 0.0), "elapsed": float(elapsed or 0.0)}
    _resume.update({"song": song, "path": path,
                    "duration": float(duration or 0.0), "elapsed": float(elapsed or 0.0),
                    "at": time.time()})
    log.info(f"已加载上次那首《{song}》（{int(elapsed)} 秒处），保持暂停，点播放才继续")
    return True


def _envelope(path: str, rate: int = 8000, hop: int = 800) -> list[float]:
    """用 ffmpeg 解成 8k 单声道，再算 10Hz 的 RMS 包络，纯 Python 不依赖 numpy。"""
    import array
    import subprocess
    proc = subprocess.run(["ffmpeg", "-v", "quiet", "-i", path, "-ac", "1", "-ar", str(rate),
                           "-f", "s16le", "-"], capture_output=True, timeout=180,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    samples = array.array("h")
    samples.frombytes(proc.stdout[: len(proc.stdout) // 2 * 2])
    env = []
    for i in range(0, len(samples) - hop, hop):
        chunk = samples[i:i + hop]
        total = 0
        for v in chunk[::8]:
            total += v * v
        env.append((total / max(1, len(chunk[::8]))) ** 0.5)
    mean = sum(env) / max(1, len(env))
    return [v - mean for v in env]


def _zscore(values):
    n = len(values)
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / n
    std = var ** 0.5 or 1.0
    return [(v - mean) / std for v in values]


def cover_lyric_start(path: str) -> float | None:
    """翻唱成品的时间轴起点：gradio 会把 wav 复制到临时目录，侧面文件留在中间层输出目录。"""
    if not path:
        return None
    candidates = [path + ".lyric.json"]
    try:
        out_dir = str(CFG.get("chorus_output_dir") or "")
        if not out_dir:
            # 配置里没写就按「设置 → 依赖路径」里的翻唱目录推，别写死盘符
            from lib import paths as _paths

            chorus_dir = _paths.get("chorus_dir")
            out_dir = os.path.join(chorus_dir, "output") if chorus_dir else ""
        if out_dir:
            candidates.append(os.path.join(out_dir, os.path.basename(path) + ".lyric.json"))
    except Exception:
        pass
    for meta_file in candidates:
        try:
            if os.path.isfile(meta_file):
                with open(meta_file, "r", encoding="utf-8") as fh:
                    return float(json.load(fh).get("start") or 0.0)
        except Exception:
            continue
    return None


def align_offset(original: str, cover: str) -> float:
    """在整首歌里找翻唱片段的位置（秒）。用归一化互相关，抗音量差和音高偏移。"""
    try:
        a = _zscore(_envelope(original))
        b = _zscore(_envelope(cover))
        if not a or not b:
            return 0.0
        seg = b[: min(len(b), 300)]
        seg_energy = sum(v * v for v in seg) or 1.0
        best, best_at = -1e18, 0
        # 10Hz 包络上滑窗：归一化相关系数，长窗口也能比
        for lag in range(max(1, len(a) - len(seg))):
            s = 0.0
            for i in range(0, len(seg), 2):
                s += a[lag + i] * seg[i]
            s = s / (seg_energy ** 0.5)
            if s > best:
                best, best_at = s, lag
        # 峰值附近做抛物线插值，精确到 0.1 秒
        if 0 < best_at < len(a) - 1:
            left = sum(a[best_at - 1 + i] * seg[i] for i in range(0, len(seg), 2)) / (seg_energy ** 0.5)
            right = sum(a[best_at + 1 + i] * seg[i] for i in range(0, len(seg), 2)) / (seg_energy ** 0.5)
            denom = left - 2 * best + right
            if denom < 0:
                shift = 0.5 * (left - right) / denom
                if abs(shift) <= 1:
                    best_at += shift
        return max(0.0, best_at / 10.0)
    except Exception as error:
        log.warning(f"歌词对齐失败: {str(error)[:100]}")
        return 0.0


        # 歌词不再占桌宠气泡，改由播放器/悬浮播放器显示


def prepare_caption(song: str) -> None:
    """后台做翻唱时给桌宠气泡一条状态（优先级 1，歌词会盖过它）。"""
    path = os.path.join(os.environ["APPDATA"], "dsh-pet-bubble", "say.txt")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"text": f"正在准备翻唱《{song}》…当前歌继续放",
                       "prio": bubble.BUBBLE_SYSTEM, "ttl": 600000}, handle, ensure_ascii=False)
    except OSError:
        pass


def _load_guard() -> dict:
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "config.json"),
                  "r", encoding="utf-8-sig") as handle:
            return (json.load(handle) or {}).get("vram_guard") or {}
    except Exception:
        return {}


def free_vram_mb() -> int | None:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.decode("utf-8", "ignore").strip().splitlines()
        return int(out[0].strip()) if out else None
    except Exception:
        return None


def total_vram_mb() -> int | None:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.decode("utf-8", "ignore").strip().splitlines()
        return int(out[0].strip()) if out else None
    except Exception:
        return None


#: 显存快照缓存：nvidia-smi 单次要 40~70ms，以前每次 /health 都同步跑两次，
#: 并发时把中台的事件循环整个堵住（实测 6 个并发 /health 把 /state 从 1.3ms 拖到 293ms）。
#: 现在后台每 8 秒刷一次，接口只读缓存；显存水位不需要亚秒级新鲜。
_VRAM_CACHE = {"value": {}, "at": 0.0}
_VRAM_LOCK = threading.Lock()
_VRAM_STARTED = False
VRAM_TTL = 8.0


def _vram_value() -> dict:
    free = free_vram_mb()
    total = total_vram_mb()
    if not free or not total:
        return {}
    used = max(0, total - free)
    return {"used": used, "total": total, "percent": round(used * 100.0 / total, 1)}


def _vram_watch() -> None:
    while True:
        try:
            value = _vram_value()
        except Exception:  # noqa: BLE001 - 读不到就保持上一次的值
            value = {}
        with _VRAM_LOCK:
            _VRAM_CACHE.update({"value": value, "at": time.time()})
        time.sleep(VRAM_TTL)


def vram_snapshot() -> dict:
    """给 /health 用：只读缓存，不在请求线程里跑 nvidia-smi。"""
    global _VRAM_STARTED
    if not _VRAM_STARTED:
        with _VRAM_LOCK:
            if not _VRAM_STARTED:
                _VRAM_STARTED = True
                threading.Thread(target=_vram_watch, daemon=True,
                                 name="vram-watch").start()
    with _VRAM_LOCK:
        return dict(_VRAM_CACHE["value"])


def _kill_marker(marker: str) -> bool:
    """按命令行标记杀进程（整词比对，见 lib.service_health.marker_match）。"""
    try:
        import psutil
    except Exception:
        return False
    from lib import service_health

    killed = False
    for proc in psutil.process_iter(["cmdline"]):
        try:
            argv = proc.info.get("cmdline") or []
        except Exception:
            continue
        if marker and service_health.marker_match(argv, marker):
            try:
                proc.terminate()
                proc.wait(timeout=8)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            killed = True
    return killed


def _kill_name(name: str) -> bool:
    try:
        import psutil
    except Exception:
        return False
    killed = False
    for proc in psutil.process_iter(["name"]):
        try:
            if (proc.info.get("name") or "").lower() == name.lower():
                proc.terminate()
                proc.wait(timeout=5)
                killed = True
        except Exception:
            continue
    return killed


def speech_active() -> bool:
    """最近有没有人在说话：麦克风在说，或者语音合成正在出声。

    2026-11-09：以前这里 GET 一次 /health，而 /health 里要跑两次 nvidia-smi——
    中台自己打自己，播放循环里每首歌要触发几十次 subprocess。
    现在直接读进程内状态，和 /health 返回的是同一份数据。
    """
    try:
        import hub_state
        return bool(hub_state.MIC_STATE["speaking"]) or int(
            hub_state.TTS_ACTIVE["count"] or 0) > 0
    except Exception:  # noqa: BLE001 - 状态模块没起来就当没人在说
        return False


#: 显存水位目标：占满到 94%，留 6% 给驱动和突发（用户定的水位）
VRAM_TARGET_PERCENT = 0.94

#: 同一首翻唱失败后多久内不再重排预处理。以前每次点歌都会清掉失败标记，
#: RVC 挂着的时候「点一次失败一次」会一直重跑预处理（2026-11-08 现场）。
COVER_FAIL_COOLDOWN = 600


def ensure_vram(need_mb: int = 0, keep_tts: bool = True, force: bool = False) -> dict:
    """按 94% 水位做预算：默认保留 GPT-SoVITS 常驻，只有真压不下才让它让位。

    need_mb 是「这次跑完预计还要吃的量」，不是「必须先空闲多少」；
    动 TTS 的条件是「空闲 < 余量 + 预计」；没传 need_mb 时就等于 6% 的保命余量（约 480MB）。
    force 只在空闲低于保命余量时才让路（见下面注释），不是无条件杀 TTS。
    """
    guard = _load_guard()
    total = total_vram_mb() or 8151
    floor = max(300, int(total * (1.0 - VRAM_TARGET_PERCENT)))
    need = max(0, int(need_mb))
    budget = floor + need
    info = {"paused_tts": False, "closed": [], "free": free_vram_mb(), "floor": floor}
    if not guard.get("enabled", True):
        return info
    if info["free"] is None:
        return info
    if not force:
        if info["free"] >= budget:
            return info
        if keep_tts and info["free"] >= floor:
            log.info(f"显存按预算贴着跑：空闲 {info['free']}MB，保命余量 {floor}MB，GPT-SoVITS 继续常驻")
            return info
    elif info["free"] >= floor:
        # force 原本是「反正要重试，先把 TTS 挪开腾地方」。但翻唱失败不一定是显存原因
        # （RVC / 中间层掉线也会失败），无条件杀 TTS 会把语音合成打挂，而且下一轮重试还会再杀，
        # 变成每 15 秒一轮的「杀 TTS → 拉起 → 再杀」（2026-11-08 现场）。
        # 改成：只有空闲真的低于保命余量才让它让路，其它情况只放行重试。
        log.info(f"显存还没到保命余量（空闲 {info['free']}MB ≥ {floor}MB），这次不让 TTS 让路")
        return info
    # 日志要能自证：写清是哪条线没过。以前一律写「空闲 X < 余量 Y」，
    # 于是出现过「空闲 5015MB < 489MB」这种自相矛盾的行，排查被带偏。
    if info["free"] < floor:
        reason = f"空闲 {info['free']}MB < 保命余量 {floor}MB"
    elif need:
        reason = (f"空闲 {info['free']}MB < 预算 {budget}MB"
                  f"（余量 {floor} + 本次预计 {need}）")
    else:
        reason = f"空闲 {info['free']}MB ≥ 余量 {floor}MB，但调用方没要求保留 TTS"
    if guard.get("pause_gpt_sovits", True):
        if _kill_marker("api_v2.py"):
            info["paused_tts"] = True
            time.sleep(4)
            log.warning(f"暂停 GPT-SoVITS 让路：{reason}")
            mark_tts_paused()
    info["free"] = free_vram_mb()
    if info["free"] is not None and info["free"] < floor:
        for app in guard.get("closable_apps") or []:
            if _kill_name(str(app)):
                info["closed"].append(app)
                time.sleep(2)
            info["free"] = free_vram_mb()
            if info["free"] is not None and info["free"] >= floor:
                break
    return info


def port_open(port: int) -> bool:
    from lib import net

    return net.port_open(port)


def resume_tts() -> None:
    """把语音合成拉起来：先看端口，已经在跑就不再开窗口；用无 pause 的静默脚本。"""
    if port_open(9880):
        log.info("语音合成还在跑，不用重启")
        return
    try:
        import tts_launch
        if not tts_launch.launch_tts_console():
            raise RuntimeError("找不到 GPT-SoVITS 的 python")
        log.info("已重新拉起 GPT-SoVITS（窗口 语音合成9880）")
        clear_tts_paused()
    except Exception as error:
        log.error(f"重启 GPT-SoVITS 失败: {str(error)[:100]}")


_prepare_doing = {"song": ""}
_preparing = {"song": "", "started": 0.0}   # 正在后台做翻唱的那首，给控制台/悬浮窗显示
_prepared = {}
_prepare_failed = {}        # queue_item_id -> 失败时间；worker 等不到结果时就靠它别再死等
_prepared_lock = threading.Lock()
_prepare_queue = queue.Queue()


def _task_key(item: dict) -> str:
    return str(item.get("queue_item_id") or item.get("command_id") or item.get("id") or id(item))


def _kick_prepare() -> None:
    """提前做「当前这首 + 下一首」：不再把整条队列都渲染完，避免语音合成一直让路。

    2026-11-02：以前只看 _queue，正在播的这首要是还没准备好就没人管，
    worker 只好自己现场再跑一遍 cover()，和这里抢显卡。
    """
    with _lock:
        items = []
        current = _current
        if (current and str(current.get("mode") or "cover") == "cover"
                and not current.get("rendered")):
            items.append(current)
        head = next((q for q in _queue if (q.get("mode") or "cover") == "cover"), None)
        if head and head.get("song"):
            items.append(head)
    for item in items:
        if not item.get("song"):
            continue
        key = _task_key(item)
        with _prepared_lock:
            if (key in _prepared or key == _prepare_doing.get("song")
                    or key in _prepare_failed):
                continue
            _prepare_doing["song"] = key
        _prepare_queue.put(dict(item))


def _prepare_worker() -> None:
    """后台按顺序把待唱的翻唱先做好，轮到时直接播。"""
    while True:
        item = _prepare_queue.get()
        if item is None:
            return
        if not isinstance(item, dict):
            item = {"song": str(item)}
        key = _task_key(item)
        song = str(item.get("song") or "")
        with _prepared_lock:
            if key in _prepared:
                continue
        # 有人在说话就先等一会儿，别让语音合成刚起来又被停
        for _ in range(20):
            if not speech_active():
                break
            time.sleep(3)
        with _prepared_lock:
            # 这里别急着清 _prepare_doing：worker 那边靠它判断「这首已经在做了」，
            # 清早了等待循环会每秒重复入队，同一首被做好几遍。
            _prepare_doing["song"] = key
            _preparing["song"] = song
            _preparing["started"] = time.time()
        if not game_mode.cover_allowed():
            # 排队期间进了游戏模式：别开始跑 RVC，直接记失败，播放时退回原唱
            with _prepared_lock:
                _prepare_failed[key] = time.time()
                _prepare_doing["song"] = ""
                if _preparing.get("song") == song:
                    _preparing["song"] = ""
            log.info(f"跳过翻唱《{song}》：{game_mode.reason()}")
            continue
        prepare_caption(song)
        guard = ensure_vram(keep_tts=True)  # 先按 94% 水位贴着跑，保留 GPT-SoVITS
        try:
            log.info(f"后台预处理: {song}（空闲显存 {guard.get('free')}MB）")
            path = cover(song, song_id=str(item.get("song_id") or ""),
                         artist=str(item.get("artist") or ""))
            if not path and not guard.get("paused_tts") and _chorus_ram_ok()[0]:
                # 贴着上限第一次可能被分离峰值顶爆：让 TTS 让位后重试一次。
                # 内存本来就不够时不重试——那次只会再打一条「内存不足」，纯噪音。
                log.warning(f"保留 TTS 时翻唱没跑通，让出显存重试一次: {song}")
                retry = ensure_vram(force=True)
                path = cover(song, song_id=str(item.get("song_id") or ""),
                             artist=str(item.get("artist") or ""))
                if retry.get("paused_tts"):
                    guard["paused_tts"] = True
            if path:
                with _prepared_lock:
                    _prepared[key] = path
                    _prepare_failed.pop(key, None)
                log.info(f"预处理完成: {song}")
                # 翻唱做好了：如果现在还在放原曲/歌单，立刻切到准备好的这首
                if _current and str(_current.get("mode") or "") != "cover" and _queue:
                    _play_flag["skip"] = True
                    log.info("翻唱就绪，切到点的那首")
            else:
                with _prepared_lock:
                    _prepare_failed[key] = time.time()
                log.warning(f"预处理失败: {song}（空闲显存 {free_vram_mb()}MB）")
        except Exception as error:
            with _prepared_lock:
                _prepare_failed[key] = time.time()
            log.error(f"预处理异常: {song} {str(error)[:120]}")
        finally:
            with _prepared_lock:
                if _preparing.get("song") == song:
                    _preparing["song"] = ""
                if _prepare_doing.get("song") == key:
                    _prepare_doing["song"] = ""
            if guard.get("paused_tts"):
                resume_tts()


def cover_retry_allowed(item) -> bool:
    """同一任务刚失败过就不许再排预处理（冷却 COVER_FAIL_COOLDOWN 秒）。

    失败时间由预处理线程写进 _prepare_failed；这里只读判断。
    以前 submit 每次都无条件清掉标记，RVC 挂着的时候会「点一次、重跑一次」。
    """
    key = _task_key(item) if isinstance(item, dict) else str(item)
    failed_at = _prepare_failed.get(key)
    if not failed_at:
        return True
    return time.time() - float(failed_at) >= COVER_FAIL_COOLDOWN


def effective_priority(source: str, user: str, given: int) -> int:
    """点歌的最终插队分值：调用方给的分 和「大航海/星守护/粉丝团」加成取大。

    为什么要这一步：插件是按「礼物价」给的 priority（送礼点歌那套），
    `privilege.py` 那份「总督 500 / 提督 300 / 舰长 200 / 星守护 200 / 粉丝团按等级」
    以前只有 `/privilege` 接口在读，点歌链路根本没人查——文档写了插队，实际不生效。

    背景歌单（source=ambient）不参与：它一直是 -100，必须留在队尾。
    `privilege.priority_of` 已经含基础分 100，所以普通观众也会拿到 100。
    """
    value = int(given or 0)
    if str(source or "").strip().lower() == "ambient":
        return value
    try:
        import privilege
        return max(value, int(privilege.priority_of(source, user).get("priority") or 0))
    except Exception as error:  # noqa: BLE001 - 特权表坏了不能影响点歌
        log.warning(f"查点歌优先级失败，按调用方的分值走：{error}")
        return value


_ADMISSION_RESULTS: dict[str, dict] = {}
_REQUEST_TIMES: list[float] = []
_ADMISSION_CAP = 4096


def _admission_result(identities, result: dict) -> dict:
    if isinstance(identities, str):
        identities = (identities,)
    for identity in identities:
        if identity:
            _ADMISSION_RESULTS[identity] = dict(result)
    while len(_ADMISSION_RESULTS) > _ADMISSION_CAP:
        _ADMISSION_RESULTS.pop(next(iter(_ADMISSION_RESULTS)))
    return dict(result)


def _sort_queue() -> None:
    now = time.time()
    _queue.sort(key=lambda item: song_limits.order_key(item, now))


def admission_context(song: str, user: str, source: str, command_id: str,
                      viewer_key: str, manual: bool, event_id: str = "",
                      song_id: str = "", artist: str = "", platform: str = "") -> dict:
    key = _song_key(song, song_id, platform, artist)
    viewer = str(viewer_key or user)
    monotonic = time.monotonic()
    guarded = song_limits.is_viewer(source, user) and not manual
    with _lock:
        _REQUEST_TIMES[:] = [at for at in _REQUEST_TIMES if monotonic - at < 60.0]
        return {
            "now": monotonic, "guarded": guarded,
            "queue_len": len(_queue),
            "request_rate": len(_REQUEST_TIMES) + (1 if guarded else 0),
            "viewer_pending": sum(1 for item in _queue
                                  if str(item.get("viewer_key") or item.get("user") or "") == viewer),
            "song_key": key, "viewer_key": viewer, "song": song,
            "event_id": event_id, "command_id": command_id,
            "seen_event_ids": set(_ADMISSION_RESULTS), "seen_command_ids": set(_ADMISSION_RESULTS),
        }


def _record_affinity_fact(item: dict, kind: str, ts: float) -> None:
    viewer_key = str(item.get("viewer_key") or "")
    queue_item_id = str(item.get("queue_item_id") or "")
    if not viewer_key or not queue_item_id:
        return
    try:
        import affinity

        affinity.record(str(item.get("user") or ""), kind,
                        source=str(item.get("source") or "douyin"), viewer_key=viewer_key,
                        event_id=f"{kind}:{queue_item_id}", ts=ts)
    except Exception as error:  # noqa: BLE001 - 好感度写盘失败不能影响点歌和结算
        log.warning(f"记录{kind}好感度失败：{str(error)[:100]}")


def submit(song: str, user: str, source: str, priority: int, mode: str = "cover",
           song_id: str = "", artist: str = "", command_id: str = "",
           queue_item_id: str = "", viewer_key: str = "", manual: bool = False,
           event_id: str = "", platform: str = "") -> dict:
    global _seq
    queue_item_id = queue_item_id or new_id("queue")
    command_id = command_id or new_id("cmd")
    event_id = str(event_id or "")
    command_identity = f"command:{command_id}" if command_id else ""
    event_identity = f"event:{event_id}" if event_id else ""
    with _lock:
        for identity, reason in ((event_identity, "event-duplicate"),
                                 (command_identity, "command-duplicate")):
            if identity in _ADMISSION_RESULTS:
                return dict(_ADMISSION_RESULTS[identity], duplicate=True, reason=reason,
                            note="这条指令已经受理过，不重复排队")
        key = _song_key(song, song_id, platform, artist)
        viewer = str(viewer_key or user)
        monotonic = time.monotonic()
        guarded = song_limits.is_viewer(source, user) and not manual
        _REQUEST_TIMES[:] = [at for at in _REQUEST_TIMES if monotonic - at < 60.0]
        if guarded:
            _REQUEST_TIMES.append(monotonic)
        context = {
            "now": monotonic, "guarded": guarded,
            "queue_len": len(_queue), "request_rate": len(_REQUEST_TIMES),
            "viewer_pending": sum(1 for item in _queue
                                  if str(item.get("viewer_key") or item.get("user") or "") == viewer),
            "song_key": key, "viewer_key": viewer, "song": song,
            "event_id": event_id, "command_id": command_id,
            "seen_event_ids": set(_ADMISSION_RESULTS), "seen_command_ids": set(_ADMISSION_RESULTS),
        }
        verdict = song_limits.evaluate(context)
        high_load = verdict.get("high_load", False)
        if high_load and _current and _song_key(
                str(_current.get("song") or ""), str(_current.get("song_id") or ""),
                str(_current.get("platform") or ""), str(_current.get("artist") or "")) == key:
            result = {"ok": True, "duplicate": True, "id": _current.get("id"),
                      "position": 0, "song": song, "mode": _current.get("mode") or "original",
                      "note": f"《{song}》正在放，不用再点"}
            return _admission_result((command_identity, event_identity), result)
        if high_load and key in _RETRYING:
            result = {"ok": True, "duplicate": True, "id": None, "position": 0, "song": song,
                      "mode": mode, "note": f"《{song}》正在等直链重试，先不重复排"}
            return _admission_result((command_identity, event_identity), result)
        if high_load:
            for existed in _queue:
                if _song_key(str(existed.get("song") or ""), str(existed.get("song_id") or ""),
                             str(existed.get("platform") or ""), str(existed.get("artist") or "")) == key:
                    position = _queue.index(existed) + 1
                    result = {"ok": True, "duplicate": True, "id": existed.get("id"),
                              "position": position, "song": song,
                              "mode": existed.get("mode") or "original",
                              "note": f"《{song}》已经在队列里，第 {position} 位"}
                    return _admission_result((command_identity, event_identity), result)
        if not verdict.get("ok") or verdict.get("duplicate"):
            log.info(f"《{song}》没排上：{verdict.get('note') or verdict.get('reason')}")
            return _admission_result((command_identity, event_identity), verdict)
        _seq += 1
        item = {"id": _seq, "song": song, "song_id": song_id, "user": user, "source": source,
                "priority": 0 if source == "ambient" else (600 if mode == "cover" else 300),
                "mode": mode, "artist": artist, "platform": platform,
                "at": time.time(), "event_id": event_id,
                "command_id": command_id, "queue_item_id": queue_item_id,
                "viewer_key": viewer_key, "manual": bool(manual), "state": "queued"}
        _queue.append(item)
        _sort_queue()
        _wake()
        song_limits.remember(key, viewer)
        save_state()
        position = _queue.index(item) + 1
    note = ""
    if mode == "cover" and not game_mode.cover_allowed():
        note = "游戏模式：翻唱中间层已关闭，先放原唱"
        with _lock:
            item["mode"] = "original"
            _sort_queue()
            save_state()
        log.info(f"《{song}》按原唱播：{note}")

    if cover_retry_allowed(item):
        with _prepared_lock:
            _prepare_failed.pop(_task_key(item), None)
    else:
        with _prepared_lock:
            failed_at = float(_prepare_failed.get(_task_key(item)) or 0.0)
        with _lock:
            item["mode"] = "original"
            _sort_queue()
            save_state()
        note = (note + "；" if note else "") + "这首翻唱刚失败过，先按原唱播"
        log.info(f"《{song}》翻唱失败冷却中（{time.time() - failed_at:.0f} 秒前），这次按原唱播")
    if mode == "cover" and _current and str((_current or {}).get("mode") or "") != "cover":
        log.info(f"点歌《{song}》已排队，当前这首先放完，后台同时准备翻唱")
    if mode == "cover" and item.get("mode") == "cover":
        _kick_prepare()
    if mode == "cover" and item.get("mode") == "original":
        ledger().release(queue_item_id, "cover-fallback")
    result = {"ok": True, "id": item["id"], "position": position, "song": song,
              "mode": item.get("mode") or "original", "note": note,
              "command_id": command_id, "queue_item_id": queue_item_id}
    _record_affinity_fact(item, "song", float(item["at"]))
    with _lock:
        return _admission_result((command_identity, event_identity), result)


def _port_open(url: str) -> bool:
    """看一眼中间层端口在不在（不依赖别的模块）。"""
    try:
        import socket
        from urllib.parse import urlparse

        parsed = urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def cover_status() -> dict:
    """翻唱能力现状：能不能跑、为什么不能、中间层端口在不在。"""
    allowed = game_mode.cover_allowed()
    reason = "" if allowed else game_mode.reason()
    return {"ok": True, "cover_allowed": allowed, "reason": reason,
            "game_mode": game_mode.active(),
            "middleware": _port_open(MW)}


def cover_ready() -> dict:
    """现在能不能真的做出翻唱：中间层在、不在游戏模式。

    RVC 没装时中间层起不来（3333 没端口），这里直接判死，别等连接失败再兜底。
    """
    status = cover_status()
    if not status.get("middleware"):
        return {"ok": False, "reason": "没装 RVC（中间层没起）"}
    if not status.get("cover_allowed"):
        return {"ok": False, "reason": status.get("reason") or "现在不能翻唱"}
    return {"ok": True, "reason": ""}


def _chorus_ram_ok() -> tuple:
    """分离模型要几个 GB 宿主内存：返回 (够不够, 可用 MB)。

    2026-11-15 纠正：这里原先按 4096MB 拦截，结果把直播点歌全挡在门外——
    实测 QQ 那边同样的中间层、可用 3GB 就能跑成（47 秒出结果），
    直播却因为预检连 /convert 都没调。现在只在「真快没内存」时才拦，
    正常情况一律照跑，失败由中间层报错、播放时退回原曲。
    阈值可用 data/config.json 的 chorus_min_free_mb 覆盖。
    """
    try:
        import psutil

        free_mb = int(psutil.virtual_memory().available / 1024 / 1024)
    except Exception:  # noqa: BLE001 - 读不到就按够处理，别把翻唱彻底挡住
        return True, -1
    need = int(CFG.get("chorus_min_free_mb") or 1200)
    return free_mb >= need, free_mb


def _cover_source_audio(song: str, song_id: str = "", artist: str = "") -> str:
    """给翻唱准备原始音频：交给翻唱插件去取（中台不再自己搜歌）。

    2026-11-15 实测：中台自己只有网易云单源，「雨爱 司凤版」只有伴奏版，1 秒失败；
    插件的音源路由有酷狗等四平台兜底，同样的歌 1 秒就能拿到正版音频。
    """
    try:
        bridged = song_bridge.fetch_chorus_audio(song, song_id=song_id, artist=artist)
    except Exception as error:  # noqa: BLE001 - 取歌失败就退回原曲
        log.warning(f"翻唱取原唱失败：{song}｜{str(error)[:100]}")
        return ""
    path = str((bridged or {}).get("path") or "")
    if path and os.path.isfile(path):
        log.info(f"翻唱原唱已就绪：{song}（插件/{(bridged or {}).get('platform') or '多音源'}）")
        return path
    log.warning(f"翻唱找不到原唱，跳过：{song}｜{(bridged or {}).get('error') or '没给原因'}")
    return ""


#: 翻唱响度目标：和普通歌曲一致（loudness.TARGET_LUFS）
COVER_TARGET_LUFS = -16.0


def _boost_cover_loudness(path: str) -> str:
    """把翻唱音量烘进文件：测出来差多少 dB 就直接补多少。

    为什么必须烘焙：
    - ffplay 的 ``-volume`` 只能 0~100，Windows 会话音量也只能 0~1，
      所以「比目标更安静的歌」在播放端根本放大不上去（loudness 的 +12dB 上限形同虚设）；
    - 翻唱是分离后重新混的（伴奏 -6dB、人声 0dB），天生比成品歌小一截，
      2026-11-15 主播反馈「翻唱声音小」。

    做法：ffmpeg 的 loudnorm 测出 LUFS → 差多少补多少 → 原地替换（同名，歌词对位不受影响）。
    想再响一点就加设置 ``chorus_boost_db``（例如 2.0），默认 0。
    """
    import subprocess

    try:
        import loudness

        lufs = loudness.measure(path)
    except Exception as error:  # noqa: BLE001 - 测不了就按原样播
        log.warning(f"翻唱响度测量失败：{str(error)[:80]}")
        return path
    if not lufs or float(lufs) <= -70.0:
        return path
    try:
        extra = float(CFG.get("chorus_boost_db") or 0.0)
    except (TypeError, ValueError):
        extra = 0.0
    # 只补不削：翻唱本来就常见 -12~-14 LUFS（比普通歌的 -16 还响），
    # 2026-11-15 实测把目标套上去反而把它压小了 4.3dB，主播听到的就是「变小了」。
    # 所以只对「比目标安静」的翻唱补增益；想整体再响就调 chorus_boost_db。
    gain = max(0.0, min(14.0, COVER_TARGET_LUFS - float(lufs) + extra))
    if gain < 0.5:
        return path
    tmp = str(path) + ".tmp.wav"
    command = ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "error", "-y",
               "-i", str(path), "-af", f"volume={gain:+.1f}dB",
               "-c:a", "pcm_s16le", tmp]
    try:
        proc = subprocess.run(command, capture_output=True, timeout=180, check=False)
    except Exception as error:  # noqa: BLE001 - 失败就播原文件
        log.warning(f"翻唱响度补偿没跑起来：{str(error)[:80]}")
        return path
    if proc.returncode != 0 or not os.path.isfile(tmp):
        log.warning(f"翻唱响度补偿失败：{path}（ffmpeg {proc.returncode}）")
        return path
    try:
        os.replace(tmp, path)
    except OSError as error:
        log.warning(f"翻唱响度文件替换失败：{str(error)[:80]}")
        return path
    log.info(f"翻唱响度补偿 {gain:+.1f}dB（{float(lufs):.1f} → 目标 {COVER_TARGET_LUFS:.1f} LUFS）")
    return path


def cover(song: str, song_id: str = "", artist: str = "") -> str | None:
    """调中间层做翻唱。开始/结束都写中间层的「优先标记」，让直播的翻唱先排。

    游戏模式下直接返回 None（调用方会退回原唱），RVC 一次都别跑。
    """
    if not game_mode.cover_allowed():
        log.info(f"游戏模式，跳过翻唱《{song}》")
        return None
    from lib import paths as _paths

    # 先把原始音频拿到本地：中间层自己的搜索没有酷狗兜底，传歌名会秒失败。
    local_audio = str(song) if os.path.isfile(str(song)) else ""
    if not local_audio:
        local_audio = _cover_source_audio(song, song_id=song_id, artist=artist)
    if not local_audio:
        return None

    # 2026-11-15：内存不够时让 GPT-SoVITS 让路——它一个进程就占 3~4GB（实测 3854MB），
    # 分离模型正是被它挤到 `bad allocation`。翻完再拉回来（见下面的 finally）。
    # 以前只在 4GB 以下直接放弃，结果 QQ 能唱、直播永远不唱；现在先腾内存再试。
    _ram_ok, _free_mb = _chorus_ram_ok()
    _paused_tts_for_cover = False
    if not _ram_ok:
        if speech_active():
            # 正在说话时别杀 TTS：会把主播的话切一半，等下一次再翻
            log.warning(f"内存不够但正在说话，这次不翻唱：{song}（可用 {_free_mb}MB）")
            return None
        if _kill_marker("api_v2.py"):
            mark_tts_paused()
            _paused_tts_for_cover = True
            time.sleep(3)
            _ram_ok, _free_mb = _chorus_ram_ok()
            log.info(f"翻唱让 GPT-SoVITS 让路，腾出内存后可用 {_free_mb}MB")
        if not _ram_ok:
            log.warning(f"内存不足（可用 {_free_mb}MB），跳过翻唱直接放原曲：{song}")
            if _paused_tts_for_cover:
                resume_tts()   # 别把 TTS 撂那儿，观众还要听说话
            return None

    chorus_dir = _paths.get("chorus_dir")
    flag = os.path.join(chorus_dir, "_work", "priority.flag") if chorus_dir else ""
    if flag:
        try:
            os.makedirs(os.path.dirname(flag), exist_ok=True)
            with open(flag, "w", encoding="utf-8") as handle:
                handle.write(str(time.time()))
        except OSError:
            pass
    payload = {"data": [local_audio, 0, 0, 0, MODEL, 4, 0, "rmvpe", 0.8, 3, 10,
                        False, False, 512, "mirroring", 1, 4, False, False, "", False, True,
                        CHORUS_SECONDS, 0, "", -6.0, "chorus", 0.35, 0.33, 0.0]}
    request = urllib.request.Request(MW + "/call/convert", data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=60) as resp:
            event_id = json.loads(resp.read().decode("utf-8"))["event_id"]
        final = None
        with urllib.request.urlopen(f"{MW}/call/convert/{event_id}", timeout=1800) as stream:
            for raw in stream:
                line = raw.decode("utf-8", "ignore").strip()
                if line.startswith("data:"):
                    try:
                        final = json.loads(line[5:].strip())
                    except json.JSONDecodeError:
                        pass
        if isinstance(final, list) and final and isinstance(final[0], dict):
            path = final[0].get("path")
            if path:
                # 生成好就先把响度补到和普通歌一致：播放端只能往小调，放大不了
                return _boost_cover_loudness(str(path))
            # 失败也要把中间层给的原因写出来（以前只写「预处理失败」，查不出是
            # 显存、内存还是 RVC 没跑通）
            detail = str(final[0].get("error") or final[0].get("msg") or "").strip()
            log.warning(f"翻唱没有产出：{song}｜{detail[:160] or '中间层没给原因'}")
    except Exception as error:
        log.error(f"翻唱失败: {str(error)[:120]}")
    finally:
        try:
            if flag:
                os.remove(flag)
        except OSError:
            pass
        if _paused_tts_for_cover:
            # 翻唱跑完（或失败）立刻把语音合成拉回来，别让机器人一直哑着
            try:
                resume_tts()
                log.info("翻唱结束，GPT-SoVITS 已拉回")
            except Exception as error:  # noqa: BLE001 - 拉不起来也要把结果交出去
                log.warning(f"拉回 GPT-SoVITS 失败：{str(error)[:80]}")
    return None


# 起播必须串行，避免 worker 和恢复线程同时创建两个播放器。
_PLAY_START_LOCK = threading.Lock()
_paused = False
#: 启动时加载好、还没点播放的那首（不占 _paused，避免挡住新点的歌）
_restore_pending: dict | None = None
_play_flag = {"skip": False}
#: 主动切歌不当作自然播完，避免重复推进背景歌单游标。
_SKIPPED = {"on": False}

#: 播放器生命周期只由 _player_begin/_player_end/_player_stop 改。
PLAYER = {"proc": None, "item": None, "path": "", "duration": 0.0}
_PLAYER_LOCK = threading.Lock()


def _player_process():
    with _PLAYER_LOCK:
        return PLAYER.get("proc")


def _player_begin(item: dict | None, path: str, duration: float, start: float) -> None:
    global _play_started, _paused
    started = time.time() - max(0.0, float(start or 0.0))
    with _PLAYER_LOCK:
        PLAYER.update({"item": dict(item or {}), "path": str(path),
                       "duration": float(duration or 0.0)})
    _play_started = started
    _paused = False


def _player_end(proc=None) -> None:
    global _play_started, _paused
    with _PLAYER_LOCK:
        if proc is not None and PLAYER.get("proc") is not proc:
            return  # 不是这一首：别把新起的那首状态清掉
        PLAYER.update({"proc": None, "item": None, "path": ""})
    _play_started = 0.0
    _paused = False


def _player_stop() -> None:
    with _PLAYER_LOCK:
        proc = PLAYER.get("proc")
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001, S110 - 杀不掉继续清理状态
            pass
    _player_end(proc)


def player_playing() -> bool:
    with _PLAYER_LOCK:
        proc = PLAYER.get("proc")
    return proc is not None and proc.poll() is None


def player_item() -> dict | None:
    with _PLAYER_LOCK:
        item = PLAYER.get("item")
    return dict(item) if item else None


def _spawn_player(args: list) -> subprocess.Popen:
    """起 ffplay。单独抽出来是为了测试能替换成不发声的假进程。"""
    return subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


#: 插件登记过的语音播放器 PID（cmdline 读不到时靠它区分，2026-11-05）
VOICE_PIDS: set[int] = set()

VOICE_CMD_MARKERS = ("-f s16le", "tts_voice_")


def _pin_session_volume(pid: int, value: float, tries: int = 12) -> bool:
    """把这个进程的会话音量钉到 value（新起的 ffplay 会继承上一次的每应用音量）。"""
    try:
        import comtypes
        from pycaw.pycaw import AudioUtilities

        comtypes.CoInitialize()
    except Exception:  # noqa: BLE001 - 拿不到就放弃，不让登记抛异常
        return False
    try:
        for _ in range(max(1, int(tries))):
            hit = False
            for session in AudioUtilities.GetAllSessions():
                if session.ProcessId == pid and session.SimpleAudioVolume is not None:
                    session.SimpleAudioVolume.SetMasterVolume(float(value), None)
                    hit = True
            if hit:
                return True
            time.sleep(0.05)
        return False
    finally:
        try:
            comtypes.CoUninitialize()
        except Exception:  # noqa: BLE001 - 清理失败无影响
            log.debug("comtypes 清理失败，忽略")


def register_voice_pid(pid: int, on: bool = True) -> None:
    """登记/注销语音播放器进程（插件起播、播完各调一次）。

    登记的同时把该进程的会话音量钉成语音值：Windows 按 exe 记忆每应用音量，
    新起的 ffplay 会继承上一次（可能是音乐那档），不钉就会出现「忽大忽小」。
    """
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return
    if on:
        VOICE_PIDS.add(value)
        _pin_session_volume(value, voice_session_volume())
    else:
        VOICE_PIDS.discard(value)


def _is_voice_cmd(cmdline) -> bool:
    """这条 ffplay 是不是在放语音。

    语音有两种：流式（-f s16le pipe:0）和文件（临时音频名带 tts_voice_）。
    两种都必须在「切歌收残留播放器」和「调音量」时区别对待，否则话会被打断、
    音量会被音乐的响度倍数带跑（2026-11-05 反馈）。
    """
    if not cmdline:
        return False
    text = " ".join(cmdline)
    return any(marker in text for marker in VOICE_CMD_MARKERS)


def _ffplay_paths(music_only: bool = True):
    """列出 ffplay 进程。music_only=True 时排除语音流播放器（-f s16le pipe:0）。

    以前这里返回全部 ffplay，切歌时「收掉残留播放器」把适配器正在说的那句语音
    一起杀了，听感就是「一换歌，话被音乐打断」。语音是另一条流，不该被音乐操作波及。
    """
    try:
        import psutil
        found = []
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            if (proc.info.get("name") or "").lower() != "ffplay.exe":
                continue
            if music_only:
                cmdline = proc.info.get("cmdline")
                if cmdline is None:
                    # 读不到命令行时不敢动手：宁可留着，也别把正在说的那句杀掉
                    continue
                if _is_voice_cmd(cmdline):
                    continue
            found.append(proc)
        return found
    except Exception:
        return []


def stop_playback() -> None:
    global _paused
    _paused = False
    # 先停登记在 PLAYER 里的那一个（正常路径）
    _player_stop()
    # 兜底：以前版本留下的孤儿 ffplay（语音流播放器不在此列）
    for old in _ffplay_paths():
        try:
            old.kill()
        except Exception:  # noqa: BLE001 - 杀不掉就算了
            pass


def _song_artist(song: str) -> str:
    """回放时尽量补上原唱歌手，多音源才找得到正版。"""
    try:
        for item in reversed(_load_history()):
            if item.get("song") == song and item.get("artist"):
                return str(item["artist"])
    except Exception:
        pass
    for item in _queue:
        if item.get("song") == song and item.get("artist"):
            return str(item["artist"])
    return ""


def replay_song(song: str) -> dict:
    """主播在控制台回放历史：直接播，不占队列、不扣钻石。"""
    # 回放期间先压住背景歌单的自动补歌，别让它抢在回放出声前插一首
    try:
        import ambient

        ambient.suppress(20.0)
    except Exception:  # noqa: BLE001, S110 - 背景歌单没起来也照常回放
        pass
    stop_playback()
    # 回放也要登记「当前这首」：不然 /state 是空的，界面看着像没播，
    # 暂停/下一首也拿不到这首歌（2026-11-08 验收发现）
    global _current
    with _lock:
        _current = {"id": 0, "song": song, "song_id": "", "mode": "original",
                    "user": "历史回放", "source": "history", "at": time.time()}
        save_state()
    try:
        path = None
        try:
            bridged = asyncio.run(song_bridge.resolve_song(song, artist=str(_song_artist(song))))
            path = bridged.get("path")
        except Exception:
            path = None
        if not path:
            return {"ok": False, "error": "找不到音频"}
        play(path)
        return {"ok": True, "song": song}
    except Exception as error:
        log.error(f"回放失败: {str(error)[:120]}")
        return {"ok": False, "error": str(error)[:120]}
    finally:
        # 回放结束（或被跳过）后清空，别让 /state 一直挂着这首
        with _lock:
            _current = None
            save_state()


def current_item() -> dict | None:
    """「现在这首」的唯一口径：优先 _current；播放器在响但没登记时，用最近一次播放记录兜底。

    背景歌单、历史回放、恢复播放走的是不同线程，_current 有空窗期；
    只要 ffplay 还在响（_play_started 非 0），界面就应该显示这首歌，
    不能出现「音乐在放、界面说没有在播」（2026-11-08 验收发现）。
    """
    if _restore_pending and not _play_started:
        pending = _restore_pending
        return {"id": 0, "song": str(pending.get("song") or ""),
                "song_id": "", "mode": "cover", "user": "上次播放",
                "source": "", "at": 0.0, "artist": ""}
    item = player_item()
    if item:
        return item
    with _lock:
        item = dict(_current) if _current else None
    if item:
        return item
    if _play_started and (_resume.get("song") or "").strip():
        return {"id": 0, "song": str(_resume["song"]), "song_id": str(_resume.get("song_id") or ""),
                "mode": str(_resume.get("mode") or ""), "user": "最近播放",
                "source": str(_resume.get("source") or ""), "at": float(_resume.get("at") or 0.0),
                "artist": ""}
    return None


def play_previous() -> dict:
    """「上一首」：从历史里挑当前这首之前的一首直接回放。

    为什么不复用「跳过 + 回放」：跳过会让背景歌单顺手补一首新的，和随后的回放抢播放
    （2026-11-08 验收发现）。这里直接挑歌、停当前、开唱，一步到位。

    循环模式是例外：单曲循环下「上一首」就是这首从头再来（用户 2026-11-10 定），
    交给 skip_current 的循环分支处理，别去翻历史。
    """
    try:
        import ambient

        # 上一首：按列表位置退一首（三种模式都走这里，和 lx-music 的 playPrev 一致），
        # 不再从播放历史里挑——历史里会留着很早以前测试点的歌。
        prev = ambient.previous_song()
        if prev:
            log.info("[上一首] 切到《%s》（循环模式下就是这首重播）", prev.get("name"))
            play_now(prev.get("name") or "", prev.get("id") or "")
            return {"ok": True, "song": prev.get("name") or "", "via": "ambient-prev"}
    except Exception as error:  # noqa: BLE001 - 判断不了就按原来的历史回放走
        log.warning(f"[上一首] 歌单判断失败：{error}")
    history = _load_history()
    if not history:
        return {"ok": False, "error": "还没有播放历史"}
    with _lock:
        current = (_current or {}).get("song")
    songs = []
    for item in reversed(history):
        name = str(item.get("song") or "").strip()
        if name and name not in songs:
            songs.append(name)
    if not songs:
        return {"ok": False, "error": "历史里没有歌名"}
    target = songs[1] if len(songs) > 1 and songs[0] == current else songs[0]
    if current in songs:
        index = songs.index(current)
        target = songs[index + 1] if index + 1 < len(songs) else songs[0]
    result = replay_song(target)
    if not result.get("ok"):
        # 回放拿不到音源（多是直链解析失败）：退回正常队列，走完整播放链路，
        # 别让「上一首」静默失败（2026-11-08 实测：选歌成功但没有音频，界面什么都没变）
        log.warning(f"[上一首] 直接回放失败（{result.get('error')}），改走队列：{target}")
        submit(target, "上一首", "history", 0, "original")
        return {"ok": True, "song": target, "via": "queue"}
    return result


def finish_business_item(item: dict, outcome: str, played_mode: str, reason: str, db) -> dict:
    queue_item_id = str(item.get("queue_item_id") or "")
    if not queue_item_id or outcome == "duplicate":
        return {"available": 0, "reserved": 0, "remainder": 0}
    previous = str(item.get("business_state") or "")
    if outcome == "completed" and played_mode == "cover":
        item["business_state"] = "settled"
        balance = db.settle(queue_item_id)
    else:
        item["business_state"] = "released"
        balance = db.release(queue_item_id, reason or outcome)
    if previous in ("settled", "released"):
        return balance
    if outcome == "completed" and played_mode == "cover":
        _record_affinity_fact(item, "sing", time.time())
    if str(item.get("mode") or "") == "cover":
        kind = "song_complete" if item["business_state"] == "settled" else "failure"
        text = (f"《{item.get('song') or ''}》已完成，剩余 {balance['available']} 次"
                if kind == "song_complete" else notice_bus.failure_text(balance))
        notice_bus.publish(kind, text, viewer_key=str(item.get("viewer_key") or ""),
                           command_id=str(item.get("command_id") or ""),
                           queue_item_id=queue_item_id, speak=False)
    return balance


def _finish_playback(item: dict, played_mode: str) -> None:
    outcome, reason = play_outcome()
    finish_business_item(item, outcome, played_mode, reason, ledger())


def _finish_item(item: dict) -> None:
    """一首歌结束后的收尾：预取下一首 + 通知背景歌单。

    **只有自然播完才算「这首播完了」**：手动「下一首」是杀掉播放器，play() 同样会返回，
    但它不算播完——背景歌单的游标已经由 ambient._next_song 推进过一次，这里再通知一次
    会把它按「刚播完的这首」拉回去，于是顺序模式隔一首、循环模式不循环（2026-11-10 现场）。
    跳过时也不预取：那会按被跳过这首的下一首去填 pending，下一次补歌就用错歌。
    """
    skipped = bool(_SKIPPED["on"])
    _SKIPPED["on"] = False
    if skipped:
        log.info("[跳过] 手动切歌，不计入播放结束：%s", str(item.get("song") or "")[:24])
        return
    _prefetch_next(item.get("song") or "")
    _notify_ambient_played(item)


def _notify_ambient_played(item: dict) -> None:
    """告诉背景歌单这首歌播完了：顺序模式下一首从它后面接，而不是从第一首。"""
    try:
        import ambient

        ambient.on_played(item)
    except Exception:  # noqa: BLE001 - 通知失败不影响正常播放
        pass


def play_now(song: str, song_id: str = "", source: str = "ambient",
             user: str = "背景歌单") -> dict:
    """主播在歌单列表里选中一首：立刻播这首，不等当前这首放完。

    参考成熟音乐软件：点一首 = 当前这首停掉，直接播它，播放列表不变。
    三件事要注意：
    1. 这次「停」是我主动杀掉的，不是自然播完，所以置 _SKIPPED，别让背景歌单
       把进度又往后推一步（刚定位好的位置会被推走）；
    2. 同源的排队（背景歌单自己排的）清掉，别让它插回来；观众的点歌保留；
    3. 当前付费翻唱被接管时先解除冻结，不能随 _current 一起直接丢掉。
    """
    _wake()          # 插播/换歌：叫醒可能在等重试的 worker
    _SKIPPED["on"] = True
    stop_playback()
    global _current
    with _lock:
        removed = [item for item in _queue if str(item.get("source") or "") == source]
        if _current and _current.get("queue_item_id"):
            finish_business_item(_current, "cancelled", str(_current.get("mode") or "cover"),
                                 "play-now-cancelled", ledger())
        _current = None
        _queue[:] = [item for item in _queue
                     if str(item.get("source") or "") != source]
        for item in removed:
            if item.get("queue_item_id"):
                ledger().release(str(item["queue_item_id"]), "play-now-cancelled")
        save_state()
    return submit(song, user, source, -100, "original", song_id=song_id)


def skip_current(advance_ambient: bool = True) -> bool:
    """跳过当前歌，返回是否真的跳了。

    手动「下一首」一律按列表往后走一首（参考 lx-music：它把 singleLoop/list 的手动切歌
    统一切成 listLoop）。这里只负责停掉当前并标记「不是自然播完」，推进交给
    ambient.skip_current（它会按当前播放方式算下一首）。
    """
    global _current
    _wake()          # 切歌/下一首：叫醒可能在等重试的 worker
    # 只杀音乐播放器，不把语音回复一起切断。
    proc = _player_process()
    killed = False
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
            killed = True
        except Exception:  # noqa: BLE001 - 杀不掉继续兜底
            pass
    else:
        for old in _ffplay_paths():
            try:
                old.kill()
                killed = True
            except Exception:  # noqa: BLE001 - 杀不掉就算了
                pass
    if killed:
        # 告诉 worker：这次是被杀掉的，别当成自然播完去推进背景歌单的游标
        _SKIPPED["on"] = True
    _play_flag["skip"] = True
    stop_playback()
    with _lock:
        skipped = _current
        if skipped and skipped.get("queue_item_id"):
            ledger().release(str(skipped["queue_item_id"]), "manual-skip")
        _current = None
        save_state()
    # 背景歌单的歌不在队列里，光把它清掉不会换歌：告诉 ambient 这一次别按循环选回同一首。
    # 而且不管刚有没有歌在放都要通知：空档期点下一首，不通知就要等它十秒防抖（2026-11-08 实测）
    if advance_ambient:
        try:
            import ambient

            ambient.skip_current()
        except Exception as error:  # noqa: BLE001 - 背景歌单没起来也不影响跳过
            log.warning(f"通知背景歌单换歌失败：{error}")
    return bool(skipped)


_PAUSE_WATCH = {"thread": None, "warned": 0.0}


def _pause_watch_loop() -> None:
    """暂停超过 10 分钟、队列里还压着歌，就在日志里喊一声。

    2026-11-01 就是这么坑的：不知道谁点了暂停，播放器被挂起，队列线程卡在
    当前这首上，后面十首歌等了几个小时，日志里一个字都没有。
    """
    while True:
        time.sleep(60)
        if not _paused:
            continue
        minutes = (time.time() - (_paused_at or time.time())) / 60.0
        if minutes < 10:
            continue
        if not (_queue or _current):
            continue
        if time.time() - _PAUSE_WATCH["warned"] < 600:
            continue
        _PAUSE_WATCH["warned"] = time.time()
        log.warning(f"播放暂停了 {minutes:.0f} 分钟，队列里还有 {len(_queue)} 首没放")


def _start_pause_watch() -> None:
    if _PAUSE_WATCH["thread"] is not None:
        return
    thread = threading.Thread(target=_pause_watch_loop, daemon=True)
    thread.start()
    _PAUSE_WATCH["thread"] = thread


def set_paused(paused: bool) -> bool:
    global _paused, _paused_at, _play_started, _restore_pending
    # 点「播放」时如果有一首「加载好但没播」的，先把它真正起播
    if not paused and _restore_pending:
        pending = _restore_pending
        _restore_pending = None
        log.info(f"播放：从 {int(pending.get('elapsed') or 0)} 秒继续《{pending.get('song') or ''}》")
        threading.Thread(target=play, daemon=True,
                         args=(pending["path"], pending["duration"], pending["elapsed"])).start()
        return True
    if paused:
        _start_pause_watch()
    # 只暂停/继续登记在自己名下的那一个播放器；没有登记才退回按特征找。
    # 注意：PLAYER 里存的是 subprocess.Popen，没有 suspend/resume，
    # 要用 psutil.Process 包一层（2026-11-08 实测报 'Popen' object has no attribute 'suspend'）
    with _PLAYER_LOCK:
        own = PLAYER.get("proc")
    procs = []
    if own is not None and own.poll() is None:
        try:
            import psutil

            procs = [psutil.Process(own.pid)]
        except Exception as error:  # noqa: BLE001 - 拿不到进程句柄就退回特征匹配
            log.warning(f"取播放器进程句柄失败：{error}")
            procs = []
    if not procs:
        procs = _ffplay_paths()
    ok = True
    for proc in procs:
        try:
            proc.suspend() if paused else proc.resume()
        except Exception as error:
            log.warning(f"暂停播放器失败：{error}")
            ok = False
    if procs and not ok:
        return False
    if paused and not _paused:
        _paused_at = time.time()
    elif not paused and _paused and _paused_at and _play_started:
        # 暂停期间不算进度，继续时把起点往后推
        _play_started += time.time() - _paused_at
        _paused_at = 0.0
    _paused = paused
    save_state()
    return True


def is_paused() -> bool:
    """界面上的「暂停」：真暂停，或者加载好了还没点播放。"""
    return bool(_paused) or _restore_pending is not None


def elapsed_seconds() -> float:
    """当前播到第几秒；暂停时停在暂停那一刻。"""
    if not _play_started:
        if _restore_pending:
            return float(_restore_pending.get("elapsed") or 0.0)
        return 0.0
    end = _paused_at if (_paused and _paused_at) else time.time()
    return max(0.0, end - _play_started)


_play_started = 0.0
_play_duration = 0.0
_paused_at = 0.0


def probe_duration(path: str) -> float:
    """读时长。子进程输出写到临时文件，避开 pythonw 下管道不支持的问题。"""
    import shutil
    import subprocess
    import tempfile
    exe = shutil.which("ffprobe")
    if not exe:
        try:
            for proc in _ffplay_paths():
                candidate = os.path.join(os.path.dirname(proc.info["exe"]), "ffprobe.exe")
                if os.path.isfile(candidate):
                    exe = candidate
                    break
        except Exception:
            exe = None
    if not exe:
        log.warning("时长读取失败：找不到 ffprobe")
        return 0.0
    handle = None
    try:
        fd, tmp = tempfile.mkstemp(suffix=".txt", prefix="probe_")
        os.close(fd)
        with open(tmp, "w", encoding="utf-8") as sink:
            subprocess.run(
                [exe, "-v", "quiet", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", path],
                stdout=sink, stderr=subprocess.DEVNULL, timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        value = float(open(tmp, "r", encoding="utf-8").read().strip() or 0)
        handle = tmp
        if value <= 0:
            log.warning(f"时长读取为 0：{os.path.basename(path)}")
        return value
    except Exception as error:
        log.warning(f"时长读取失败：{os.path.basename(path)} {error}")
        return 0.0
    finally:
        if handle:
            try:
                os.unlink(handle)
            except OSError:
                pass


FADE_IN_SECONDS = 1.2
FADE_OUT_SECONDS = 2.0


def _fade_filter_args(duration: float, start: float = 0.0) -> list:
    """给 ffplay 拼 -af 淡入淡出参数。

    - 渐入固定 1.2 秒；从上次进度续播也照做，接上时不会「啪」一下。
    - 渐出要总时长：结尾前 2 秒开始压。时长未知或太短就不做渐出。
    """
    filters = ["afade=t=in:st=0:d=%.2f" % FADE_IN_SECONDS]
    total = float(duration or 0.0)
    if total > FADE_IN_SECONDS + FADE_OUT_SECONDS + 1.0:
        # ffplay 的滤镜时间轴用的是文件里的绝对时间，-ss 跳转不会把它归零
        out_start = max(FADE_IN_SECONDS, total - FADE_OUT_SECONDS)
        if out_start > float(start or 0.0) + 1.0 and out_start < total - 0.5:
            filters.append("afade=t=out:st=%.2f:d=%.2f" % (out_start, FADE_OUT_SECONDS))
    return ["-af", ",".join(filters)]


_PLAY_RESULT = {"outcome": "failed", "reason": "not-started"}


def play_outcome() -> tuple[str, str]:
    return str(_PLAY_RESULT["outcome"]), str(_PLAY_RESULT["reason"])


def play(path: str, duration: float = 0.0, start: float = 0.0) -> bool | None:
    """播一首，期间可以被暂停、继续或跳过；start>0 时从上次进度接着放。"""
    global _paused, _play_duration
    _PLAY_RESULT.update({"outcome": "failed", "reason": "invalid-path"})
    if not path or (not str(path).startswith("http") and not os.path.isfile(path)):
        return False
    _paused = False
    global _restore_pending
    _restore_pending = None      # 真起播了，之前「待播」的那首就不算数了
    start = max(0.0, float(start or 0.0))
    with _lock:
        item = dict(_current or {})
    _player_begin(item, path, duration, start)
    _resume.update({"song": str(item.get("song") or ""), "song_id": str(item.get("song_id") or ""),
                    "mode": str(item.get("mode") or ""), "source": str(item.get("source") or ""),
                    "path": str(path), "duration": float(duration or 0.0),
                    "elapsed": start, "at": time.time()})
    _t_play = time.time()
    with _PLAY_START_LOCK:
        # 同一个真实进程、同一首歌且正在起播窗口内，不重复创建。
        current_proc = _player_process()
        if (current_proc is not None and current_proc.poll() is None
                and str(PLAYER.get("path") or "") == str(path)
                and start <= 0.5 and time.time() - _play_started < 3):
            log.info("已经在放这首，跳过重复起播")
            _PLAY_RESULT.update({"outcome": "duplicate", "reason": "already-playing"})
            return True
        # 同一时刻只能有一个播放器：先把残留的 ffplay 收掉，避免两首叠着放
        strays = _ffplay_paths()
        if strays:
            log.info(f"收掉 {len(strays)} 个上次没退干净的播放器")
            for other in strays:
                try:
                    other.terminate()
                except Exception:
                    pass
            time.sleep(0.4)
        _play_duration = duration if path.startswith("http") else probe_duration(path)
        _play_flag["skip"] = False
        saved_volume = max(0.0, min(1.0, _load_volume()))
        VOLUME["base"] = saved_volume
        # 切歌时如果正在说话，新歌直接从压低后的音量开始，别先在底下炸一下再压
        VOLUME["duck"] = float(DUCK.get("factor") or 0.5) if DUCK.get("on") else 1.0
        # 响度归一化：每首歌按整体响度补增益，让不同歌听起来一样响。
        # 不能用 wait=True：在线直链要 ffmpeg 边下边分析，实测 2~3 秒，
        # 起播就被这一句拖住（2026-11-08 实测：下载 0.3s、探测 0.05s，唯独这里最慢）。
        # 没缓存就先用 0dB 起播，同时在后台算好存起来，下次/下一首自然就准了。
        # 响度键统一用「歌身份」：预取时也用同一个键，缓存才不会两份
        cache_key = str(item.get("song_id") or item.get("song") or "") or str(path)
        try:
            import loudness

            gain = loudness.gain_for(path, cache_key, wait=False)
            if gain is None:
                gain = 0.0
                loudness.warm(path, cache_key)
                log.info(f"响度还没缓存，先按 0dB 起播，后台补算：《{item.get('song') or ''}》")
        except Exception:
            gain = 0.0
        set_ratio(10 ** (float(gain) / 20.0))
        # 播放器音量只做响度归一化：滑杆和压低走 Windows 会话音量（这样系统里看到的就是滑杆）
        play_volume = max(0.0, min(1.0, float(VOLUME["ratio"])))
        args = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet",
                "-volume", str(int(play_volume * 100))]
        # 淡入淡出：起手 1.2 秒渐入，结尾 2 秒渐出，避免切歌时突然起音/突然断掉。
        # 用 ffplay 的 -af 滤镜，不动音量、不和避让打架；时长未知（部分直链）就只做渐入。
        fade_args = _fade_filter_args(_play_duration, start)
        if fade_args:
            args += fade_args
        if start > 0.5:
            args += ["-ss", f"{start:.1f}"]
        try:
            proc = _spawn_player(args + [path])
        except Exception as error:  # noqa: BLE001 - 创建失败不能留下假播放状态或弄死 worker
            log.error(f"[起播] 播放器创建失败：{error}")
            _set_notice(f"播放器启动失败：{str(error)[:60]}")
            _PLAY_RESULT.update({"outcome": "failed", "reason": str(error)[:160]})
            _player_end()
            return False
        with _PLAYER_LOCK:
            PLAYER["proc"] = proc
        if item.get("queue_item_id"):
            ledger().mark_playing(str(item["queue_item_id"]))
        _PLAY_RESULT.update({"outcome": "playing", "reason": ""})
        log.info("[起播] 起进程 %dms", int((time.time() - _t_play) * 1000))
    try:
        # 等音频会话真的出现再设音量：以前死等 0.4 秒，会话早就好了也得干耗。
        # 现在会话一出现就走（通常几十毫秒），最多等 0.6 秒兜底（2026-11-08 优化）
        _wait_started = time.time()
        try:
            music_value = float(_session_volumes()[0])
        except Exception:  # noqa: BLE001 - 读不到就按当前比例钉
            music_value = float(VOLUME["ratio"])
        _session_ready = False
        while time.time() - _wait_started < 0.6:
            if _pin_session_volume(proc.pid, music_value, tries=1):
                _session_ready = True
                break
            time.sleep(0.03)
        _apply()
        log.info("[起播] 首帧就绪 %dms（会话%s）", int((time.time() - _t_play) * 1000),
                 "已出现" if _session_ready else "未等到")
        last_save = 0.0
        while proc.poll() is None:
            if _play_flag.get("skip"):
                _PLAY_RESULT.update({"outcome": "skipped", "reason": "manual-skip"})
                stop_playback()
                return
            if time.time() - last_save > 5:
                last_save = time.time()
                _resume["elapsed"] = round(start + (time.time() - _play_started), 1)
                _resume["at"] = time.time()
                save_state()
            time.sleep(0.5)
    except Exception as error:  # noqa: BLE001 - 播放异常按失败结算，不让 worker 退出
        _PLAY_RESULT.update({"outcome": "failed", "reason": str(error)[:160]})
        return False
    finally:
        _player_end(proc)
        if _PLAY_RESULT["outcome"] != "duplicate":
            code = proc.poll()
            if code == 0 and _PLAY_RESULT["outcome"] != "skipped":
                _PLAY_RESULT.update({"outcome": "completed", "reason": ""})
            elif _PLAY_RESULT["outcome"] != "skipped":
                _PLAY_RESULT.update({"outcome": "failed", "reason": f"player-exit-{code}"})


_prefetch_lock = threading.Lock()
_PREFETCH = {"token": 0, "song": "", "at": 0.0}


def _peek_next_item() -> dict:
    """下一首是谁：有点歌就用点歌队列头，否则问背景歌单（不推进状态）。"""
    with _lock:
        if _queue:
            return dict(_queue[0])
    try:
        import ambient

        return dict(ambient.peek_next() or {})
    except Exception as error:  # noqa: BLE001 - 预取失败不影响播放
        log.warning("[预取] 取下一首失败：%s", str(error)[:60])
        return {}


def _item_song(item: dict) -> str:
    """队列项用 song/song_id，背景歌单项用 name/id，这里统一取名字。"""
    return str(item.get("song") or item.get("name") or "")


def _item_id(item: dict) -> str:
    return str(item.get("song_id") or item.get("id") or "")


def _prefetch_next(current_song: str = "") -> None:
    """起播后立刻预取下一首的音频 + 响度；同一首刚预取过就不重复。"""
    nxt = _peek_next_item()
    song = _item_song(nxt)
    if not song:
        return
    identity = _song_key(song, _item_id(nxt), str(nxt.get("platform") or ""),
                         str(nxt.get("artist") or ""))
    with _prefetch_lock:
        # 单曲循环时下一首就是当前这首：也要缓存，否则每次都重新解析直链、走远程流。
        # 但要防止一分钟内反复重下同一首。
        if _PREFETCH.get("key") == identity and time.time() - float(_PREFETCH.get("at") or 0) < 60:
            return
        _PREFETCH["token"] += 1
        token = _PREFETCH["token"]
        _PREFETCH["key"] = identity
        _PREFETCH["song"] = song
        _PREFETCH["at"] = time.time()
    threading.Thread(target=_prefetch_worker, args=(dict(nxt), token), daemon=True).start()


def _prefetch_worker(item: dict, token: int) -> None:
    song = _item_song(item)
    try:
        song_id = _item_id(item)
        stream = song_bridge.resolve_stream(song, song_id)
        url = str((stream or {}).get("url") or "")
        if not url:
            log.info("[预取] %s 没有直链，跳过", song)
            return
        key = song_cache.key_for(song_id, song, song_cache.source_of(url),
                                 str(item.get("artist") or ""))
        with _prefetch_lock:
            if _PREFETCH["token"] != token:
                return        # 已经切歌，这次预取作废
        path = song_cache.ensure(url, key)
        if not path:
            log.warning("[预取] %s 音频没下下来", song)
            return
        try:
            import loudness

            loudness.warm(path, song_id or song)
        except Exception:  # noqa: BLE001, S110 - 响度算不出来不影响播放
            pass
        log.info("[预取] %s 已缓存（%s）", song, os.path.basename(path))
    except Exception as error:  # noqa: BLE001 - 预取失败只记日志
        log.warning("[预取] %s 失败：%s", song, str(error)[:80])


def _apply_media_metadata(item: dict, metadata: dict) -> None:
    def same_instance(left: dict, right: dict) -> bool:
        return (str(left.get("id") or "") == str(right.get("id") or "")
                and str(left.get("song") or "") == str(right.get("song") or "")
                and float(left.get("at") or 0.0) == float(right.get("at") or 0.0)
                and (not left.get("queue_item_id") or not right.get("queue_item_id")
                     or left.get("queue_item_id") == right.get("queue_item_id")))

    song_id = str(metadata.get("id") or "")
    changed = False
    with _lock:
        current = _current
        if current and same_instance(current, item):
            if song_id:
                current["song_id"] = song_id
            current["platform"] = str(metadata.get("platform") or "")
            current["media_id"] = str(metadata.get("media_id") or "")
            if not current.get("artist"):
                current["artist"] = str(metadata.get("artist") or "")
            if (song_id and str(_resume.get("song") or "") == str(current.get("song") or "")
                    and str(_resume.get("mode") or "") == str(current.get("mode") or "")):
                _resume["song_id"] = song_id
            changed = True
    with _PLAYER_LOCK:
        played = PLAYER.get("item")
        if played and same_instance(played, item):
            updated = dict(played)
            if song_id:
                updated["song_id"] = song_id
            updated["platform"] = str(metadata.get("platform") or "")
            updated["media_id"] = str(metadata.get("media_id") or "")
            if not updated.get("artist"):
                updated["artist"] = str(metadata.get("artist") or "")
            PLAYER["item"] = updated
            changed = True
    if changed:
        save_state()


def _fill_meta_background(item: dict) -> None:
    """后台补歌曲 ID、歌手和平台，原曲起播不等这一步。"""
    try:
        bridged = asyncio.run(song_bridge.resolve_song(
            str(item.get("song") or ""),
            artist=str(item.get("artist") or _song_artist(str(item.get("song") or ""))),
            song_id=str(item.get("song_id") or ""), platform=str(item.get("platform") or "")))
        _apply_media_metadata(item, bridged)
    except Exception as error:  # noqa: BLE001 - 补信息失败不影响播放
        log.warning(f"[起播] 后台补歌手信息失败：{str(error)[:80]}")


def worker() -> None:
    global _current
    while True:
        # 正在恢复上次播放：让恢复线程独占播放器，别被队列/背景歌单顶掉
        if _restoring["on"]:
            # 但队列里的下一首不能干等：恢复的那首可能还有两三分钟，
            # 这段时间正好够把点好的翻唱渲染出来，恢复一结束就能直接接上。
            _kick_prepare()
            time.sleep(1)
            continue
        with _lock:
            if not _current and _queue:
                _current = _queue.pop(0)
                _drop_duplicates(str(_current.get("song") or ""))
                save_state()
        _kick_prepare()
        # 当前这首要唱翻唱、后台还没做好：就在这里等，别自己再跑一遍 cover()。
        # 2026-11-02 之前判断的是 _queue[0]，可当前这首已经被 pop 进 _current 了，
        # 于是永远不进等待分支，直接现场做翻唱，和预处理线程抢同一张卡：
        # 两遍里失败一遍，已经做好的那份还晾在 _prepared 里，最后打「翻唱没出来，改放原曲」。
        item_now = _current
        if item_now and str(item_now.get("mode") or "cover") == "cover":
            song_now = str(item_now.get("song") or "")
            task_now = _task_key(item_now)
            with _prepared_lock:
                ready = task_now in _prepared
            if not ready and task_now not in _prepare_failed:
                started = time.time()
                log.info(f"等后台预处理: {song_now}")
                while True:
                    with _prepared_lock:
                        if task_now in _prepared:
                            break
                        failed = task_now in _prepare_failed
                    if failed:
                        log.warning(f"后台预处理没成功: {song_now}，现场做一次")
                        break
                    with _lock:
                        if _current is not item_now:
                            break
                    if time.time() - started > 300:
                        log.warning(f"等后台预处理超时: {song_now}，现场做一次")
                        break
                    _kick_prepare()
                    time.sleep(1)
        if _current:
            item = _current
            mode = item.get("mode") or "cover"
            meta = None
            if mode == "original":
                # 原曲模式播的是直链，起播不需要 resolve_song（那是联网搜歌，实测 1-3 秒）。
                # 放到后台补歌手/平台信息，让出声快一拍（2026-11-08 优化）
                local = None
                threading.Thread(target=_fill_meta_background,
                                 args=(dict(item),), daemon=True).start()
            else:
                try:
                    try:
                        bridged = asyncio.run(song_bridge.resolve_song(
                            item["song"], artist=str(item.get("artist") or _song_artist(item["song"])),
                            song_id=str(item.get("song_id") or ""),
                            platform=str(item.get("platform") or "")))
                        local = bridged.get("path")
                        meta = {"source": bridged.get("source") or "bridge",
                                "id": bridged.get("id") or song_bridge.resolved_id(item["song"]),
                                "platform": bridged.get("platform") or "",
                                "artist": bridged.get("artist") or item.get("artist") or "",
                                "name": item.get("song")}
                        _apply_media_metadata(item, meta)
                    except Exception:
                        local, meta = None, None
                except Exception as error:
                    log.error(f"取歌失败: {str(error)[:120]}")
                    local = None
            # 本地有文件就先在后台算响度（在线直链要边下边分析，起播时才算会拖几秒）
            if local and not str(local).startswith("http"):
                try:
                    import loudness

                    loudness.warm(str(local), str(item.get("song_id") or item.get("song") or ""))
                except Exception:  # noqa: BLE001, S110 - 预分析失败不影响播放
                    pass
            if mode == "original":
                if local and str(local).startswith("http"):
                    pass
                stream = None
                _t_resolve = time.time()
                try:
                    stream = song_bridge.resolve_stream(item["song"], item.get("song_id") or "")
                except Exception as error:
                    log.warning(f"直链获取失败: {str(error)[:100]}")
                log.info("[起播] 解析直链 %dms（%s）", int((time.time() - _t_resolve) * 1000),
                         (stream or {}).get("source") or "无")
                if stream and stream.get("url"):
                    log.info(f"在线播放: {item['song']}（{stream.get('source')}）")
                    if not meta:
                        meta = {"source": stream.get("source") or "stream"}
                    key = song_cache.key_for(str(item.get("song_id") or ""),
                                             item["song"], song_cache.source_of(stream["url"]),
                                             str(item.get("artist") or ""))
                    _t_cache = time.time()
                    cached = song_cache.get(key)
                    log.info("[起播] 缓存%s %dms", "命中" if cached else "未命中",
                             int((time.time() - _t_cache) * 1000))
                    if cached:
                        song_cache.touch(key)
                        log.info(f"用缓存文件播放: {item['song']}")
                    # 起播前就把下一首拉下来：几秒钟的短歌也能在这几秒里下完，
                    # 播完直接命中缓存；以前是播完（_finish_item）才开始预取，
                    # 短歌永远来不及，表现为「循环同一首每次都要重新下载」
                    # （2026-11-10 用户反馈）。
                    threading.Thread(target=_prefetch_next, args=(item["song"],),
                                     daemon=True).start()
                    if cached:
                        play(cached, float(stream.get("duration") or 0))
                    else:
                        play(stream["url"], float(stream.get("duration") or 0))
                    _finish_playback(item, "original")
                    _RETRYING.discard(_song_key(str(item.get("song") or "")))
                    _FAILED.pop(str(item.get("song_id") or ""), None)
                    _FAILED.pop(_song_key(str(item.get("song") or "")), None)
                    _finish_item(item)
                    with _lock:
                        _current = None
                        save_state()
                    continue
                if item.get("song_id") and str(item.get("source") or "") == "ambient":
                    # 拿不到直链多半是网易云接口还没起来/临时抽风：放回队首等一会儿重试，
                    # 连试 5 次都失败才跳过（2026-11-08 开机时一首首被跳过的现场）
                    tries = int(item.get("_retry") or 0) + 1
                    api_up = _netease_api_up()
                    if tries >= 5:
                        if not api_up:
                            _set_notice("网易云接口(3003)没起来，已跳过这首歌")
                        elif _netease_login_state() is False:
                            # 接口在、但 cookie 失效：这是「以前能放，现在突然全放不了」的典型
                            _set_notice("网易云登录已过期，去控制台重新登录")
                        else:
                            _set_notice(f"《{item['song']}》暂无直链，已跳过")
                        log.warning(f"歌单这首 5 次都拿不到直链，跳过：《{item['song']}》")
                        # 记进失败冷却，歌单 20 分钟内不再自动选它；
                        # 否则下一秒又选同一首、计数归零，就是无限循环（用户实测的「卡死」）
                        mark_failed(str(item.get("song") or ""), str(item.get("song_id") or ""))
                        _RETRYING.discard(_song_key(str(item.get("song") or "")))
                        finish_business_item(item, "failed", "original", "stream-retries-exhausted", ledger())
                        with _lock:
                            _current = None
                            save_state()
                        continue
                    item["_retry"] = tries
                    # 重试期间占住这首歌的名额：否则别的入口（背景歌单/点歌）
                    # 会再排一份，两路同时重试、互相盖状态
                    _RETRYING.add(_song_key(str(item.get("song") or "")))
                    if tries == 1:
                        _set_notice(f"《{item['song']}》拿不到直链，正在重试")
                    if tries == 1 and not api_up:
                        # 第一次就失败且 3003 不在：直接告诉面板，别等 50 秒
                        _set_notice("网易云接口(3003)没起来，歌先放不了")
                    log.warning(f"拿不到直链，等 10 秒重试（第 {tries} 次）：《{item['song']}》")
                    with _lock:
                        _current = None
                        save_state()
                    # 可唤醒的等待：这 10 秒里有人点歌/切歌，立刻醒
                    woke = _WAKE.wait(10)
                    _WAKE.clear()
                    with _lock:
                        if woke:
                            # 被新请求叫醒：让新点的先播，这首挪到队尾继续重试
                            _queue.append(item)
                            log.info(f"重试被打断，先播新点的：《{item['song']}》排到队尾")
                        else:
                            _queue.insert(0, item)
                        save_state()
                    continue
                if local:
                    play(local)
                else:
                    _PLAY_RESULT.update({"outcome": "failed", "reason": "source-not-found"})
                _finish_playback(item, "original")
                _prefetch_next(str(item.get("song") or ""))
                with _lock:
                    _current = None
                    save_state()
                continue
            # 已经预渲染好的直接播，别再做显存检查和切歌控制（那两步能拖几十秒）
            with _prepared_lock:
                path = _prepared.pop(_task_key(item), None)
            if path:
                log.info(f"用预渲染结果: {item['song']}")
            else:
                guard = ensure_vram(keep_tts=True)
                path = cover(local or item["song"], song_id=str(item.get("song_id") or ""),
                             artist=str(item.get("artist") or ""))
                if guard.get("paused_tts"):
                    resume_tts()
            if not path:
                log.warning(f"翻唱没出来，改放原曲: {item['song']}")
                finish_business_item(item, "degraded", "original", "cover-unavailable", ledger())
                try:
                    stream = song_bridge.resolve_stream(item["song"], item.get("song_id") or "")
                    if stream and stream.get("url"):
                        play(stream["url"], float(stream.get("duration") or 0))
                        _finish_playback(item, "original")
                    else:
                        _why = str((stream or {}).get("error") or "没给原因")
                        log.warning(f"原曲兜底也没找到可播直链，跳过这首：{item['song']}｜{_why}")
                        finish_business_item(item, "failed", "original", _why, ledger())
                except Exception as error:
                    log.error(f"原曲兜底也失败: {str(error)[:100]}")
                    finish_business_item(item, "failed", "original", str(error)[:100], ledger())
                with _lock:
                    _current = None
                    save_state()
                continue
            if path:
                try:
                    exact = cover_lyric_start(path)
                    if exact is not None:
                        off = exact
                        log.info(f"歌词起点（精确）: {round(off, 1)} 秒")
                    else:
                        off = align_offset(local, path) if local else 0.0
                        log.info(f"歌词起点（估算）: {round(off, 1)} 秒")
                    item["lyric_start"] = round(off, 1)
                    _push_history(item)
                except Exception as error:
                    log.warning(f"歌词起点失败（不影响播放）: {str(error)[:80]}")
                # 标上「这首已经出过成品」：播完 _prepared 里就被 pop 了，
                # 不标记的话 _kick_prepare 会把当前这首当没做过，再渲染一遍。
                with _lock:
                    item["rendered"] = True
                play(path)
                _finish_playback(item, "cover")
            _prefetch_next(str(item.get("song") or ""))
            with _lock:
                _current = None
                save_state()
        else:
            # 空闲时的小睡决定「有歌进来多久开播」：0.5 秒太钝，切歌会慢半拍（2026-11-08 优化）
            time.sleep(0.12)


TTS_PAUSE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "tts_paused.json")


def mark_tts_paused(seconds: int = 900) -> None:
    try:
        os.makedirs(os.path.dirname(TTS_PAUSE_FILE), exist_ok=True)
        with open(TTS_PAUSE_FILE, "w", encoding="utf-8") as handle:
            json.dump({"until": time.time() + seconds}, handle)
    except OSError:
        pass


def clear_tts_paused() -> None:
    try:
        os.remove(TTS_PAUSE_FILE)
    except OSError:
        pass


VOLUME_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "player_volume.json")

# 音量只认这三个数：用户设定的基础值、当前歌的响度倍数、说话时的压低系数
VOLUME = {"base": None, "ratio": 1.0, "duck": 1.0}


def _load_volume() -> float:
    try:
        with open(VOLUME_FILE, "r", encoding="utf-8") as fh:
            return float(json.load(fh).get("volume", 0.7))
    except Exception:
        return 0.7


VOLUME_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "volume_writes.log")


def _log_volume_write(value: float) -> None:
    """记下谁把基础音量写成了多少，带上调用栈。

    2026-11-01 排查「重启后音量变小」时，只看到 player_volume.json 从 0.70 掉到 0.32，
    查不出是谁写的。以后再有这种情况直接看 data/volume_writes.log 的最后几行。
    """
    try:
        import traceback
        frames = [f.strip().replace("\n", " ") for f in traceback.format_stack()[:-2]]
        frames = [f for f in frames if "queue_svc.py" not in f][-3:]
        with open(VOLUME_LOG, "a", encoding="utf-8") as fh:
            fh.write(f"{time.time():.2f} base={value:.2f} <- " + " | ".join(frames) + "\n")
    except Exception:
        pass


def _save_volume(value: float) -> None:
    try:
        os.makedirs(os.path.dirname(VOLUME_FILE), exist_ok=True)
        with open(VOLUME_FILE, "w", encoding="utf-8") as fh:
            json.dump({"volume": round(value, 2)}, fh)
        _log_volume_write(value)
    except Exception:
        pass


def _base() -> float:
    if VOLUME["base"] is None:
        VOLUME["base"] = max(0.0, min(1.0, _load_volume()))
    return float(VOLUME["base"])


def _effective() -> float:
    """会话音量 = 滑杆(基础音量) × 压低；响度归一化不在这里（见 play 里的 -volume）。"""
    duck = 1.0 if _cover_playing() else VOLUME["duck"]
    return max(0.0, min(1.0, _base() * duck))


def _cover_playing() -> bool:
    """当前放的是不是翻唱：翻唱是节目本体，不被语音避让压低（用户要求 2026-11-15）。"""
    try:
        with _PLAYER_LOCK:
            item = dict(PLAYER.get("item") or {})
        return str(item.get("mode") or "") == "cover"
    except Exception:  # noqa: BLE001 - 判断失败就按正常避让
        return False


def _session_volumes() -> tuple[float, float]:
    """音乐和语音各自的音量。

    音乐会话音量 = 滑杆 × 压低（响度归一化改由播放器自身的 -volume 负责，系统合成器里看到的数字就等于滑杆）；**语音不能乘**——
    ratio 是「这首 BGM 该放大/缩小多少」，和说话音量无关。之前恢复音量时把
    base×ratio 一起套到语音播放器上：ratio 0.42 的歌会让语音只有 0.24，
    换到更安静的歌 ratio 更低，听感就是「连续回复一次比一次小声」（2026-11-05 反馈）。

    目标响度（2026-11-05 用户给定，单位 LUFS）：
      语音 -21（区间 -24~-18）；
      音乐不压时 -21（区间 -24~-18）：loudness 把歌拉到 -16，再乘基础音量 0.57 正好约 -21；
      音乐压低时 -27（区间 -30~-24）：duck 0.5 = -6 dB。
    语音那头实测：GPT-SoVITS 出来的文件约 -19.7 LUFS，所以语音播放器给 0.86
    （10^((-21 - (-19.7))/20)），不再是基础音量——基础音量是「音乐那一路」的手感。
    """
    return _effective(), voice_session_volume()


#: 语音增益：人工标定的常数（用户实测选定 2.8）。
#: 2026-11-05 重写：不再用「目标 LUFS - 参考 LUFS」反算——那个参考值量出来是 -21.7，
#: 和代码里写的 -19.7 差了 2 dB，导致怎么调都对不上。现在只有一个数，改它就是改响度。
VOICE_GAIN = 2.2          # 兜底值；真正生效的是设置里的 voice.gain
_GAIN_CACHE = {"at": 0.0, "value": VOICE_GAIN}


def voice_gain() -> float:
    """语音 PCM 增益（弹幕回复、麦克风回复、解说、主动互动共用这一个数）。

    2026-11-07：以前硬编码 2.8，用户觉得桌宠语音偏响；现在从设置读 voice.gain，
    设置页「语音识别与缓存」里能自己调。缓存 5 秒，别每块 PCM 都去 stat 文件。
    """
    now = time.time()
    if now - _GAIN_CACHE["at"] > 5:
        try:
            from lib import settings

            value = float(settings.get("voice.gain"))
            _GAIN_CACHE["value"] = max(0.5, min(4.0, value))
        except Exception:  # noqa: BLE001 - 读不到就用兜底值
            _GAIN_CACHE["value"] = VOICE_GAIN
        _GAIN_CACHE["at"] = now
    return _GAIN_CACHE["value"]


def voice_session_volume() -> float:
    """播放器（ffplay）的 Windows 会话音量：固定 1.0，增益统一走 PCM。"""
    return 1.0


def _set_sessions_volume(value: float, music_only: bool = False, persist: bool = True,
                        voice_value: float | None = None) -> None:
    """调 ffplay 的音量；music_only 时跳过语音流播放器（-f s16le），只压音乐。

    voice_value 给了就按播放器类型分别设：音乐用 value，语音流用 voice_value
    （语音不吃响度倍数，见 _session_volumes）。
    """
    try:
        import comtypes
        import psutil
        from pycaw.pycaw import AudioUtilities

        comtypes.CoInitialize()
        targets = {}
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            if (proc.info.get("name") or "").lower() != "ffplay.exe":
                continue
            pid = int(proc.info["pid"])
            cmd = " ".join(proc.info.get("cmdline") or [])
            is_voice = pid in VOICE_PIDS or _is_voice_cmd(cmd)
            if music_only and is_voice:
                continue
            targets[proc.info["pid"]] = voice_value if (is_voice and voice_value is not None) else value
        matched = 0
        voice_sessions = 0
        for session in AudioUtilities.GetAllSessions():
            if session.Process and session.ProcessId in targets:
                session.SimpleAudioVolume.SetMasterVolume(targets[session.ProcessId], None)
                matched += 1
        # 记下这次到底改到了几个播放器：匹配不到就是静默没压，日志必须看得见
        DUCK_STAT["sessions"] = matched
        if voice_value is not None and value != voice_value:
            voice_sessions = sum(1 for pid, target in targets.items() if target == voice_value)
            _duck_log(f"apply music={value:.2f} voice={voice_value:.2f} "
                      f"voice_sessions={voice_sessions} matched={matched}")
    except Exception as error:
        log.error(f"音量设置失败: {str(error)[:120]}")
    finally:
        try:
            comtypes.CoUninitialize()
        except Exception:
            pass
    if not music_only and persist:
        _save_volume(value)
    return value


def _apply(music_only: bool = False) -> float:
    """按 基础×响度×压低 算一次实际音量，统一出口；语音单独给基础音量。"""
    music, voice = _session_volumes()
    return _set_sessions_volume(music, music_only=music_only, persist=False,
                                voice_value=None if music_only else voice)


def set_ratio(ratio: float) -> float:
    VOLUME["ratio"] = max(0.0, min(4.0, float(ratio)))
    return _apply()


def set_base(value: float) -> float:
    VOLUME["base"] = max(0.0, min(1.0, float(value)))
    _save_volume(VOLUME["base"])
    return _apply()


def apply_volume(value: float | None = None) -> float:
    """手动设基础音量；不传就重新读盘上的值再应用。"""
    if value is None:
        VOLUME["base"] = None
        return _apply()
    return set_base(value)


def _fade_value(start: float, target: float, seconds: float, setter) -> None:
    steps = max(1, int(seconds / 0.03))
    for i in range(1, steps + 1):
        setter(start + (target - start) * (i / steps))
        time.sleep(0.03)


# factor 0.5 = -6 dB：语音 -21 时音乐被压到 -27（用户要的音乐区间 -30~-24）
DUCK = {"factor": 0.38, "timer": None, "release": None, "on": False}
DUCK_STAT = {"sessions": 0}  # 上一次压低实际改到了几个音乐播放器


VOICE_LEVEL = {"db": -20.0, "at": 0.0}


def voice_level(rms: float) -> None:
    """每块语音给一个电平，用来动态决定音乐压多深。"""
    try:
        import math
        db = 20.0 * math.log10(max(1.0, float(rms)) / 32767.0)
    except Exception:
        return
    now = time.time()
    # 平滑得更慢：逐块的电平本来就抖，跟得太紧会让音乐一抽一抽
    old = VOICE_LEVEL["db"]
    VOICE_LEVEL["db"] = old * 0.85 + db * 0.15 if now - VOICE_LEVEL["at"] < 2.0 else db
    VOICE_LEVEL["at"] = now
    if not DUCK.get("on"):
        return
    # 兜底定时器每 5 秒续一次就够，别每块语音都重建一个 Timer
    if now - float(DUCK.get("armed") or 0) > 5.0:
        if DUCK.get("timer"):
            DUCK["timer"].cancel()
        DUCK["timer"] = threading.Timer(30.0, duck_end)
        DUCK["timer"].daemon = True
        DUCK["timer"].start()
        DUCK["armed"] = now
    # 关键：两次调整至少隔 0.8 秒，变化不足 0.08 不动，
    # 否则每 60 毫秒起步一次淡入淡出，叠在一起就是抽搐
    if now - float(DUCK.get("last_adjust") or 0) < 0.8:
        return
    target = duck_target()
    if abs(target - float(VOLUME["duck"])) > 0.08:
        DUCK["last_adjust"] = now
        threading.Thread(target=_duck_to, args=(target, 0.35), daemon=True).start()


def duck_target() -> float:
    """人声低就压狠一点，人声高少压，夹在 0.22~0.45。"""
    try:
        db = float(VOICE_LEVEL["db"])
        return max(0.22, min(0.45, 10 ** ((db - 10.0 + 20.0) / 20.0)))
    except Exception:
        return float(DUCK.get("factor") or 0.5)


def _duck_to(target: float, seconds: float) -> None:
    _fade_value(VOLUME["duck"], target,
                seconds, lambda v: (VOLUME.__setitem__("duck", v), _apply(music_only=True)))
    # 每次渐变结束记一行：sessions=0 就说明 pycaw 没匹配到音乐播放器（等于没压）
    _duck_log(f"fade-done target={target:.2f} sessions={DUCK_STAT['sessions']}")


DUCK_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "duck.log")


def _duck_log(message: str) -> None:
    try:
        with open(DUCK_LOG, "a", encoding="utf-8") as fh:
            fh.write(f"{time.time():.2f} {message} base={_base():.2f} ratio={VOLUME['ratio']:.2f} duck={VOLUME['duck']:.2f} on={DUCK['on']}\n")
    except Exception:
        pass


def duck_start() -> None:
    """说话时把音乐压低（只压音乐，不碰语音流）。"""
    _duck_log("start-called")
    if DUCK["on"]:
        _duck_log("start-skip-already-on")
        # 已经在压也必须把「恢复」的定时器撤掉：上一句说完挂了 0.6 秒恢复，
        # 这一句紧接着开口时它还没到点，不撤的话音乐会在第二句说到一半弹回去
        # （用户听到的就是「只有第一句压低，后面几句都不压」）。
        if DUCK["release"]:
            DUCK["release"].cancel()
            DUCK["release"] = None
        # 已经在压也要续命：一句话超过 30 秒时，兜底定时器会把音乐弹回来
        if DUCK["timer"]:
            DUCK["timer"].cancel()
        DUCK["timer"] = threading.Timer(30.0, duck_end)
        DUCK["timer"].daemon = True
        DUCK["timer"].start()
        return
    DUCK["on"] = True
    threading.Thread(target=_duck_to, args=(duck_target(), 0.35), daemon=True).start()
    if DUCK["release"]:
        DUCK["release"].cancel()
        DUCK["release"] = None
    if DUCK["timer"]:
        DUCK["timer"].cancel()
    DUCK["timer"] = threading.Timer(30.0, duck_end)
    DUCK["timer"].daemon = True
    DUCK["timer"].start()


def duck_end(delay: float = 2.2) -> None:
    """说完别急着恢复：下一句在延时内来了就继续压着。"""
    if not DUCK["on"]:
        return
    if DUCK["release"]:
        DUCK["release"].cancel()
    DUCK["release"] = threading.Timer(delay, _duck_release)
    DUCK["release"].daemon = True
    DUCK["release"].start()


# 谁在占用「压低音乐」：语音回复和游戏解说可能同时开口，必须引用计数——
# 否则先结束的一方会把音乐抬起来，另一边还在说，听感就是话说到一半音乐突然变大。
DUCK_HOLDERS: set[str] = set()


def duck_hold(name: str = "voice") -> None:
    """登记一个占用方并压低；重复调用只会刷新计时，不会叠加。"""
    DUCK_HOLDERS.add(str(name))
    duck_start()


def duck_release(name: str = "voice", delay: float = 2.2) -> None:
    """注销占用方；只有所有人都结束才恢复音量。"""
    DUCK_HOLDERS.discard(str(name))
    if not DUCK_HOLDERS:
        duck_end(delay=delay)


def _duck_release() -> None:
    _duck_log("release-called")
    if not DUCK["on"]:
        return
    DUCK["on"] = False
    DUCK["release"] = None
    if DUCK["timer"]:
        DUCK["timer"].cancel()
        DUCK["timer"] = None
    threading.Thread(target=_duck_to, args=(1.0, 0.5), daemon=True).start()


log = get_logger("queue")
HISTORY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "play_history.json")
#: 播放历史只记这么久：更早的多半是测试歌，留着只会被「上一首」翻出来
HISTORY_MAX_AGE = 24 * 3600.0


def _load_history() -> list:
    """读播放历史：只认最近 HISTORY_MAX_AGE 小时内的。

    历史是全局累积的，里面会留下很早以前测试点的歌（2026-11-10 用户点「上一首」
    蹦出昨天的日语测试歌，还得现场按名字搜音源，界面像卡死）。旧条目读的时候就丢掉。
    """
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as fh:
            items = json.load(fh)
    except Exception:
        return []
    if not isinstance(items, list):
        return []
    cutoff = time.time() - HISTORY_MAX_AGE
    kept = []
    for item in items:
        if not isinstance(item, dict) or not item.get("song"):
            continue
        try:
            at = float(item.get("at") or 0)
        except (TypeError, ValueError):
            at = 0.0
        if not at or at < cutoff:
            continue
        kept.append(item)
    return kept


def _push_history(item: dict) -> None:
    try:
        history = _load_history()
        entry = {"song": item.get("song"), "user": item.get("user"),
                 "mode": item.get("mode"), "source": item.get("source"),
                 "at": time.time()}
        if history and history[-1].get("song") == entry["song"]:
            return
        history.append(entry)
        history = history[-200:]
        with open(HISTORY_FILE, "w", encoding="utf-8") as fh:
            json.dump(history, fh, ensure_ascii=False, indent=1)
    except Exception:
        pass


if __name__ == "__main__":
    # 以前这里自带一个 http.server（8897）当备用入口；路由早迁到 hub.py 了，
    # 那个 Handler 里还留着 /submit 旁路，是最后一条能绕过闸子的排歌路径。
    # 现在只当中台内部模块用：这里直接拒绝，免得再起一个进程多开一份队列/播放器。
    raise SystemExit("queue_svc 只作为模块被 hub.py 导入，没有独立服务入口；要跑服务请起 hub.py")

# 缓存清理已拆到 lib/media_cache.py（P8 第 1 步）：保留同名转发，调用方不用改
# 2026-11-07：上限改成从设置读（voice.cache_limit_mb），
# CACHE_LIMIT / CACHE_TARGET 两个常量换成了 _limits()，这里不再转发它们。
from lib.media_cache import (  # noqa: F401  # noqa: E402,F401
    CACHE_DIRS,
    _cache_size,
    _limits,
    cache_watch,
    cleanup_cache,
)
