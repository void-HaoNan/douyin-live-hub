"""打开控制台时对齐一次：让 9880 的权重跟 GPT-SoVITS 插件选的那套一致。

为什么需要：插件在 `initialize()` 里把 `model.gpt_path` / `model.sovits_path` 发给 9880；
而 9880 是我们拉起来的（命令行只有 `api_v2.py`，没带 -g/-s），所以 9880 一重启，
权重就退回预训练底模，直播间说话的音色跟着变，得等插件那边重新加载才换回来。

口径（2026-11-09 用户确认）：**打开控制台时做一次**，而且是赶在语音服务还没完全
加载好的空窗里做——中台启动（控制台冷启动 / 全部关闭后重开都会拉起中台）时拉一条后台线程，
等 9880 能应答，拿插件配置里的两个路径比一次，不一致就用插件同样的接口替它换回来，
然后线程结束。不做轮询、不按时重测。插件目录一个字节都不改，只读它的配置。
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import hub_state
from hub_state import log

API_ROOT = "http://127.0.0.1:9880"

STATE_FILE = os.path.join(hub_state.HERE, "data", "tts_sync_state.json")

READY_TIMEOUT = 90.0    # 等 9880 起来（冷启动要加载底模，通常 40 秒内）
READY_INTERVAL = 2.0

_THREAD_LOCK = threading.Lock()
_STARTED = {"on": False}
_WARNED_MODEL = {"at": 0.0, "text": ""}


def _load_json(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as error:  # noqa: BLE001 - 读坏了按「没有」处理，不能让同步线程挂掉
        hub_state.record_error(f"读取 {os.path.basename(path)}", error)
        return {}


def _save_json(path: str, data: dict) -> bool:
    """先写临时文件再替换：同步随时可能被打断，不能留下半个 JSON。"""
    tmp = f"{path}.tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except OSError as error:
        hub_state.record_error(f"保存 {os.path.basename(path)}", error)
        return False


def _sig(path: str) -> str:
    """文件指纹：路径 + 修改时间 + 大小。同名文件被替换也能看出来。"""
    path = str(path or "").strip()
    if not path:
        return ""
    try:
        stat = os.stat(path)
    except OSError:
        return ""
    return f"{path}|{int(stat.st_mtime)}|{stat.st_size}"


def _targets() -> dict:
    """插件选的模型权重，只认真实存在的文件（插件里填错路径时别把 9880 弄挂）。"""
    model = hub_state.tts_model()
    targets = {}
    for key in ("gpt_path", "sovits_path"):
        path = str(model.get(key) or "").strip()
        if path and os.path.isfile(path):
            targets[key] = path
    return targets


def _identity() -> dict | None:
    """9880 现在是谁在跑：pid + 启动时间。重启过就一定对不上。"""
    try:
        import psutil
    except Exception:  # noqa: BLE001 - 没装 psutil 就退化成「不检查进程身份」
        return None
    try:
        for proc in psutil.process_iter(["pid", "cmdline", "create_time"]):
            info = proc.info or {}
            if "api_v2.py" in " ".join(info.get("cmdline") or []):
                return {"pid": int(info.get("pid") or 0),
                        "started": round(float(info.get("create_time") or 0.0), 1)}
    except Exception as error:  # noqa: BLE001 - 查不到就当这次没查，不影响主流程
        log.debug("查 9880 进程失败：%s", str(error)[:60])
    return None


def _has_psutil() -> bool:
    try:
        import psutil  # noqa: F401 - 只探一下有没有装
    except Exception:  # noqa: BLE001 - 没有就跳过等待，直接比一次
        return False
    return True


def _post_weights(endpoint: str, path: str) -> tuple[bool, str]:
    """和插件 GSVApiClient.set_gpt_weights 一样：GET + weights_path 查询参数。"""
    url = f"{API_ROOT}/{endpoint}?" + urllib.parse.urlencode({"weights_path": path})
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=120) as response:
            return True, response.read(200).decode("utf-8", "replace")[:120]
    except Exception as error:  # noqa: BLE001 - 换权重失败要把原因带回日志
        return False, str(error)[:160]


def _warn_model(text: str) -> None:
    """同一条失败 60 秒内只报一次。"""
    now = time.time()
    if text == _WARNED_MODEL["text"] and now - float(_WARNED_MODEL["at"] or 0) < 60:
        return
    _WARNED_MODEL.update({"text": text, "at": now})
    log.warning(text)


def ensure_model(identity_fn=None, post_fn=None) -> dict:
    """让 9880 的权重跟插件 `model` 段一致；已经一致时什么都不做。"""
    identity_fn = identity_fn or _identity
    post_fn = post_fn or _post_weights
    if hub_state.TTS_ACTIVE["count"] > 0:
        return {"changed": False, "reason": "正在合成语音，等这条说完"}
    targets = _targets()
    if not targets:
        return {"changed": False, "reason": "插件没配可用的模型文件"}
    identity = identity_fn()
    if not identity:
        return {"changed": False, "reason": "9880 没在跑"}
    state = _load_json(STATE_FILE)
    sig = {key: _sig(path) for key, path in targets.items()}
    if state.get("identity") == identity and state.get("sig") == sig:
        return {"changed": False, "reason": "已同步"}
    applied, failed = [], []
    for key, endpoint in (("gpt_path", "set_gpt_weights"), ("sovits_path", "set_sovits_weights")):
        path = targets.get(key)
        if not path:
            continue
        ok, detail = post_fn(endpoint, path)
        if ok:
            applied.append(os.path.basename(path))
            log.info(f"语音模型跟着插件换：{os.path.basename(path)}")
        else:
            failed.append(detail)
    if failed:
        _warn_model(f"语音模型同步失败：{failed[0]}")
        return {"changed": False, "error": failed[0], "applied": applied}
    _save_json(STATE_FILE, {"identity": identity, "sig": sig,
                            "applied": applied, "at": time.time()})
    if applied:
        log.info("语音模型和插件一致了：" + "、".join(applied))
    return {"changed": bool(applied), "applied": applied}


def _api_ready() -> bool:
    """9880 的 HTTP 接口真的能应答了吗。

    只看进程在不在是不够的：api_v2 要先加载底模（实测 30~50 秒），这期间进程活着、
    端口也可能已经在听，但 /set_gpt_weights 会被拒——启动时抢跑一次，
    就留下「语音模型同步失败：连接被拒」然后没有下文（2026-11-13 全新部署实测）。
    """
    base = hub_state.TTS_API.rsplit("/", 1)[0]
    try:
        with urllib.request.urlopen(base + "/docs", timeout=1.5) as response:
            return bool(getattr(response, "status", 200))
    except urllib.error.HTTPError:
        return True          # 有 HTTP 响应就说明服务活着，只是这个路径不对
    except Exception:        # noqa: BLE001 - 连不上就是还没好
        return False


def _wait_ready(deadline: float) -> bool:
    """等 9880 真正能应答：冷启动要先加载底模，这期间换权重要失败。"""
    if not _has_psutil():
        return True
    while time.time() < deadline:
        if _identity() and _api_ready():
            return True
        time.sleep(READY_INTERVAL)
    return False


def _run_once() -> dict:
    """控制台启动时的这一次比对：等 9880 起来，比一次，不一致就换，然后结束。"""
    if not _wait_ready(time.time() + READY_TIMEOUT):
        _warn_model(f"打开控制台时没等到 9880（{int(READY_TIMEOUT)} 秒），这次没做模型对比")
        return {"changed": False, "reason": "9880 没在跑"}
    return ensure_model()


def status() -> dict:
    """给 `/tts/sync` 看的现状：插件选了什么、上次同步记的是什么。"""
    targets = _targets()
    state = _load_json(STATE_FILE)
    return {
        "model": {
            "targets": {key: os.path.basename(path) for key, path in targets.items()},
            "applied": state.get("applied") or [],
            "checked_at": state.get("at") or 0,
        },
        "api": _identity(),
        "rule": "中台启动时对齐一次，不轮询",
    }


def start() -> None:
    """中台启动时拉一条后台线程：对齐一次插件选的权重，然后结束。

    只允许起一次：这条线程跑完就没了，重复调用不该再比一次。
    """
    with _THREAD_LOCK:
        if _STARTED["on"]:
            return
        _STARTED["on"] = True
        threading.Thread(target=_main, name="tts-sync", daemon=True).start()


def _main() -> None:
    try:
        _run_once()
    except Exception as error:  # noqa: BLE001 - 启动时的一次性任务失败不能影响中台
        log.warning(f"打开控制台时的模型对比失败：{str(error)[:120]}")
