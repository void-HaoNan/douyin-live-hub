"""显存守卫的回归测试：force 不再无条件杀 TTS，且日志要说真话。

2026-11-08 现场两件事：
1. RVC 掉线 → 翻唱失败 → ensure_vram(force=True) 每轮杀一次 GPT-SoVITS；
2. 日志写成「空闲 5015MB < 489MB」，自相矛盾，把排查带偏。
这里用假数据把判断和日志文案一起钉死。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import queue_svc as svc


class Capture:
    def __init__(self):
        self.lines = []

    def info(self, message, *args):
        self.lines.append(("info", message % args if args else message))

    def warning(self, message, *args):
        self.lines.append(("warning", message % args if args else message))

    def error(self, message, *args):
        self.lines.append(("error", message % args if args else message))


def run_case(free_mb: int, *, force: bool, keep_tts: bool, need_mb: int = 0) -> dict:
    """把显存查询、进程操作和日志都换掉，只跑判断逻辑。"""
    killed = []
    capture = Capture()
    originals = (svc.free_vram_mb, svc.total_vram_mb, svc._kill_marker,
                 svc.mark_tts_paused, svc._load_guard, svc.time.sleep, svc.log)
    svc.free_vram_mb = lambda: free_mb
    svc.total_vram_mb = lambda: 8151
    svc._kill_marker = lambda marker: killed.append(marker) or True
    svc.mark_tts_paused = lambda: None
    svc._load_guard = lambda: {"enabled": True, "pause_gpt_sovits": True}
    svc.time.sleep = lambda _seconds: None
    svc.log = capture
    try:
        info = svc.ensure_vram(need_mb=need_mb, force=force, keep_tts=keep_tts)
    finally:
        (svc.free_vram_mb, svc.total_vram_mb, svc._kill_marker,
         svc.mark_tts_paused, svc._load_guard, svc.time.sleep, svc.log) = originals
    info["killed"] = killed
    info["warnings"] = [text for level, text in capture.lines if level == "warning"]
    info["infos"] = [text for level, text in capture.lines if level == "info"]
    return info


def main() -> int:
    failures = []

    # 1) 显存宽裕时 force 只放行重试，不杀 TTS（对应修复 1）
    info = run_case(5000, force=True, keep_tts=True)
    if info["killed"] or info["paused_tts"]:
        failures.append(f"空闲 5000MB 时仍然杀了 TTS：{info}")
    if not any("不让 TTS 让路" in line for line in info["infos"]):
        failures.append(f"没打出「不让 TTS 让路」：{info['infos']}")

    # 2) 真的低于保命余量（8151 的 6% ≈ 489MB）才让路，日志写「保命余量」
    info = run_case(200, force=True, keep_tts=True)
    if not info["killed"] or not info["paused_tts"]:
        failures.append(f"空闲 200MB 时应该杀 TTS，实际：{info}")
    if not any("保命余量 489MB" in line and "空闲 200MB" in line
               for line in info["warnings"]):
        failures.append(f"低显存时日志没说清「空闲 < 保命余量」：{info['warnings']}")

    # 3) 有 need_mb 时日志要写预算，不能写成「空闲 < 余量」（对应修复 2）
    info = run_case(3000, force=False, keep_tts=False, need_mb=4000)
    if not info["killed"]:
        failures.append(f"空闲 3000MB、预算 4489MB 时应该杀 TTS：{info}")
    message = " ".join(info["warnings"])
    if "预算 4489MB" not in message or "本次预计 4000" not in message:
        failures.append(f"预算不足时日志没写预算：{info['warnings']}")
    if "< 保命余量" in message:
        failures.append(f"预算不足被写成了「低于保命余量」：{info['warnings']}")

    # 4) 非 force + 保留 TTS + 空闲高于余量：照旧不杀
    info = run_case(1000, force=False, keep_tts=True)
    if info["killed"]:
        failures.append(f"keep_tts 时不该杀 TTS：{info}")

    # 5) 非 force + 不保留 TTS + 空闲低于余量：照旧杀，日志说「没要求保留 TTS」
    info = run_case(200, force=False, keep_tts=False)
    if not info["killed"]:
        failures.append(f"keep_tts=False 且显存吃紧时应该杀 TTS：{info}")
    if not info["warnings"]:
        failures.append(f"杀 TTS 却没打 warning：{info}")

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"显存守卫测试：{len(failures)} 项失败")
        return 1
    print("显存守卫测试：5 项全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
