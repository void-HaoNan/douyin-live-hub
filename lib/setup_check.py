"""首次启动自检：只读探测这台机器能不能把直播跑起来。

规格来自 `docs/首次启动与依赖交付方案-2026-11-11.md` §10.2。
设计约束（照规格，别自己加戏）：

1. **全部只读**：探测失败只记原因，不抛异常、不改用户配置；
2. **每项都说清「下一步做什么」**，不出现「去看日志」；
3. 结果落 `data/setup_state.json`，主界面据此决定要不要显示横幅；
4. 不可用的能力（比如没有 N 卡时的 RVC）标 ``blocked``，**不算缺失**，
   免得「还有 1 项没配好」永远消不掉。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from lib import apppaths, net, settings

STATE_FILE = os.path.join(apppaths.app_dir(), "data", "setup_state.json")

#: 直播软件：装哪一个都行，只要求「至少一个」
LIVE_APPS = ("path.douyin_app", "path.bilibili_app")


# ---------------------------------------------------------------- 单项探测
def _probe_gpu() -> dict:
    """有 N 卡才算满足（RVC / 翻唱要 CUDA）。"""
    try:
        # 2026-11-12：pythonw 是无控制台的 GUI 进程，拉 nvidia-smi 这种控制台程序
        # 会闪一个黑窗口。加 CREATE_NO_WINDOW 才不会闪（用户实测每次启动闪两下，
        # 另一处是 check_all 把显卡探了两遍，见下面的说明）。
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4, check=False,
            encoding="utf-8", errors="replace", creationflags=flags)
    except (OSError, subprocess.SubprocessError):
        return {"ok": False, "detail": "没检测到 NVIDIA 显卡（nvidia-smi 跑不起来）",
                "fix": "没有 N 卡也能直播，只是翻唱 / RVC 用不了"}
    first = next((line for line in (out.stdout or "").splitlines() if line.strip()), "")
    if out.returncode != 0 or not first:
        return {"ok": False, "detail": "没检测到 NVIDIA 显卡",
                "fix": "没有 N 卡也能直播，只是翻唱 / RVC 用不了"}
    return {"ok": True, "detail": first.strip(), "fix": ""}


def _probe_ffmpeg() -> dict:
    """播放音乐、合成音频都要 ffplay/ffmpeg。"""
    found = []
    for name in ("ffmpeg", "ffplay"):
        path = shutil.which(name + ".exe") or shutil.which(name)
        if path:
            found.append(name)
    if len(found) == 2:
        return {"ok": True, "detail": "系统 PATH 里有 ffmpeg / ffplay", "fix": ""}
    return {"ok": False,
            "detail": "缺 " + "、".join(n for n in ("ffmpeg", "ffplay") if n not in found),
            "fix": "装一个 ffmpeg，或把它解压到包的 _deps\\ffmpeg\\bin 下"}


def _probe_vad() -> dict:
    """麦克风断句要 silero_vad.onnx，这个随包带，缺了说明包不完整。"""
    root = Path(apppaths.app_dir())
    for candidate in (root / "models" / "silero_vad.onnx",
                      root.parent / "models" / "silero_vad.onnx"):
        if candidate.is_file():
            return {"ok": True, "detail": "models\\silero_vad.onnx 就位", "fix": ""}
    return {"ok": False, "detail": "包里缺 models\\silero_vad.onnx",
            "fix": "重新解压完整包（这个文件随包带）"}


def _probe_astrbot() -> dict:
    path = str(settings.get("path.astrbot_exe") or "")
    if path and os.path.isfile(path):
        return {"ok": True, "detail": path, "fix": ""}
    if net.port_open(6186):
        return {"ok": True, "detail": "6186 上已经有 AstrBot 在跑", "fix": ""}
    return {"ok": False, "detail": "没找到 AstrBot",
            "fix": "在「设置 → 依赖路径」里选 astrbot.exe，或者先把它装上"}


def _probe_tts() -> dict:
    folder = str(settings.get("path.tts_dir") or "")
    if folder and os.path.isfile(os.path.join(folder, "api_v2.py")):
        return {"ok": True, "detail": folder, "fix": ""}
    if net.port_open(9880):
        return {"ok": True, "detail": "9880 上已经有语音合成在跑", "fix": ""}
    return {"ok": False, "detail": "没找到 GPT-SoVITS",
            "fix": "在「设置 → 依赖路径」里选 GPT-SoVITS 目录（认 api_v2.py）"}


def _probe_netease() -> dict:
    folder = str(settings.get("path.netease_dir") or "")
    if folder and os.path.isfile(os.path.join(folder, "start.ps1")):
        return {"ok": True, "detail": folder, "fix": ""}
    if net.port_open(3003):
        return {"ok": True, "detail": "3003 上已经有网易云接口在跑", "fix": ""}
    return {"ok": False, "detail": "没找到网易云接口",
            "fix": "在「设置 → 依赖路径」里选网易云接口目录（认 start.ps1）"}


def _probe_pet() -> dict:
    folder = str(settings.get("path.pet_dir") or "")
    if folder and os.path.isdir(os.path.join(folder, "pet")):
        return {"ok": True, "detail": folder, "fix": ""}
    return {"ok": False, "detail": "没找到桌宠目录",
            "fix": "在「设置 → 依赖路径」里选桌宠目录（认里面的 pet 文件夹）"}


def _probe_rvc(has_gpu: bool) -> dict:
    if not has_gpu:
        return {"ok": False, "blocked": True,
                "detail": "这台机器没有 N 卡，RVC 变声用不了",
                "fix": "不需要处理：没有 N 卡时 RVC 本来就关着"}
    folder = str(settings.get("path.rvc_dir") or "")
    if folder and os.path.isfile(os.path.join(folder, "webui.py")):
        return {"ok": True, "detail": folder, "fix": ""}
    return {"ok": False, "blocked": True,
            "detail": "没装 RVC（可选组件）",
            "fix": "想用变声再装；不装不影响直播、点歌、语音回复"}


def _probe_live_app() -> dict:
    for key in LIVE_APPS:
        path = str(settings.get(key) or "")
        if path and os.path.isfile(path):
            return {"ok": True, "detail": path, "fix": ""}
    return {"ok": False, "detail": "还没指定直播软件",
            "fix": "在「设置 → 依赖路径」里选抖音直播伴侣或 B 站直播姬（用 OBS 推流可以不填）"}


def _probe_keys() -> dict:
    """检查当前实际选择的聊天和识别连接，不读取已废弃的覆盖字段。"""
    import asr_upload
    from lib import llm_pick

    conn = llm_pick.chat_conn(str(settings.get("llm.chat_provider") or ""))
    if not str(conn.get("key") or "").strip():
        return {"ok": False, "detail": "当前聊天模型没有可用 API Key",
                "fix": "在「回复与模型」选择已配置的提供商，或填写完整的自定义连接"}
    check = asr_upload.validate()
    if not check.get("ok"):
        reason = str(check.get("reason") or "当前识别服务不可用")
        return {"ok": False, "detail": reason,
                "fix": "在「声音与识别」选择可用服务，并检查对应密钥"}
    model = str(conn.get("model") or conn.get("id") or "当前模型")
    return {"ok": True, "detail": f"大模型（{model}）与当前识别连接可用", "fix": ""}


def _probe_room() -> dict:
    try:
        import config as hub_config

        cfg = hub_config.load()
    except Exception:  # noqa: BLE001 - 读不到配置就当没填
        return {"ok": False, "detail": "读不到直播配置", "fix": "在「设置 → 状态信息」里填房间号"}
    douyin = str(cfg.get("douyin_room_id") or "").strip()
    bili = str(cfg.get("bilibili_room") or "").strip()
    if douyin or (bili and bili != "0"):
        return {"ok": True, "detail": f"抖音 {douyin or '未填'} / B站 {bili or '未填'}", "fix": ""}
    return {"ok": False, "detail": "还没填房间号",
            "fix": "在「设置 → 状态信息」里填抖音房间号（或 B 站房间号）"}


# ---------------------------------------------------------------- 汇总
#: 探测顺序 = 向导里显示的顺序
CHECKS = (
    ("gpu", "显卡", _probe_gpu),
    ("ffmpeg", "ffmpeg", _probe_ffmpeg),
    ("vad", "麦克风断句模型", _probe_vad),
    ("astrbot", "AstrBot", _probe_astrbot),
    ("tts", "GPT-SoVITS", _probe_tts),
    ("netease", "网易云接口", _probe_netease),
    ("pet", "桌宠", _probe_pet),
    ("live_app", "直播软件", _probe_live_app),
    ("keys", "账号与密钥", _probe_keys),
    ("room", "房间号", _probe_room),
)


def banner_signature(state: dict) -> str:
    """横幅的「身份」＝版本 + 缺失项。这两个都没变，用户关过就不该再弹。"""
    missing = ",".join(str(item) for item in (state.get("missing_titles") or []))
    return f"{state.get('version') or ''}|{missing}"


def banner_dismissed(state: dict) -> bool:
    """用户点过 × 且结论没变 → 这次不显示横幅。"""
    return bool(state) and str(state.get("banner_dismissed") or "") == banner_signature(state)


def dismiss_banner(state: dict) -> None:
    """把「当前签名已关闭」写进 data/setup_state.json。"""
    data = dict(state or {})
    data["banner_dismissed"] = banner_signature(data)
    save_state(data)


def check_all() -> dict:
    """跑一遍全部探测，返回 {checked_at, items, missing, blocked, ready}。

    只读：不写盘、不改配置。要落盘请用 ``save_state(result)``。
    """
    gpu = _probe_gpu()
    has_gpu = bool(gpu.get("ok"))
    items = []
    for item_id, title, probe in CHECKS:
        if item_id == "gpu":
            # 复用开头那次探测：这里再调一次就会第二次拉起 nvidia-smi，
            # 用户看到的第二个黑窗口就是它（2026-11-12 实测）
            result = gpu
        elif item_id == "rvc":
            result = _probe_rvc(has_gpu)
        else:
            result = probe()
        items.append({
            "id": item_id,
            "title": title,
            "ok": bool(result.get("ok")),
            "blocked": bool(result.get("blocked")),
            "detail": str(result.get("detail") or ""),
            "fix": str(result.get("fix") or ""),
        })
    # RVC 排在显卡后面，但只作为「可选」出现，不参与缺失计数
    rvc = _probe_rvc(has_gpu)
    items.insert(1, {"id": "rvc", "title": "RVC 变声", "ok": bool(rvc.get("ok")),
                     "blocked": True, "detail": str(rvc.get("detail") or ""),
                     "fix": str(rvc.get("fix") or "")})
    missing = [i for i in items if not i["ok"] and not i["blocked"]]
    try:
        from lib import version as _version

        stamp = _version.version()
    except Exception:  # noqa: BLE001 - 读不到版本就不写版本戳
        stamp = ""
    return {
        "checked_at": time.time(),
        "version": stamp,
        "items": items,
        "missing": len(missing),
        "missing_titles": [i["title"] for i in missing],
        "ready": not missing,
    }


def save_state(result: dict) -> str:
    """把自检结果写进 data\\setup_state.json（界面读它决定要不要显示横幅）。"""
    data = dict(result)
    data.setdefault("checked_at", time.time())
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_FILE)
    except OSError:
        return ""
    return STATE_FILE


def load_state() -> dict:
    try:
        with open(STATE_FILE, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def summary(result: dict) -> str:
    """给横幅用的一句话。"""
    if not result:
        return ""
    missing = int(result.get("missing") or 0)
    if missing <= 0:
        return "自检通过，可以开播了"
    titles = "、".join(result.get("missing_titles") or [])
    return f"还有 {missing} 项没配好：{titles}"
