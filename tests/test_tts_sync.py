"""回归：打开控制台时只做一次模型比对，不做轮询、不定时重测。

背景（2026-11-09）：9880 是我们拉起来的（命令行只有 api_v2.py），一重启权重就退回
预训练底模，直播间音色跟着变；插件那边要等 initialize() 才换回来。用户确认的口径是
**每次打开控制台时在后台比一次**，赶在语音服务还没完全加载好的空窗里对齐，然后停。

这里不连真 9880，只验：挑哪两个权重文件、什么时候该换、失败不留假状态、
启动那次只跑一遍、没有循环。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import hub_state
from lib import features, tts_sync

DEFAULTS = {"ref_audio_path": "", "prompt_text": "", "prompt_lang": "zh",
            "speed_factor": 1.0, "fragment_interval": 0.3, "text_lang": "zh"}


def _reset() -> None:
    hub_state._tts_cache = {"mtime": 0.0, "params": {}, "model": {}}


def _write_cfg(path: str, model: dict) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"default_params": DEFAULTS, "model": model}, handle, ensure_ascii=False)


def _file(dirname: str, name: str) -> str:
    path = os.path.join(dirname, name)
    with open(path, "wb") as handle:
        handle.write(b"\x00" * 16)
    return path


def main() -> int:
    failures: list[str] = []
    tmp = tempfile.mkdtemp(prefix="tts_sync_")
    cfg_path = os.path.join(tmp, "plugin.json")
    cfg_backup = hub_state.TTS_CFG
    state_backup = tts_sync.STATE_FILE

    def check(title: str, ok: bool, detail: str = "") -> None:
        if not ok:
            failures.append(f"{title}：{detail}")

    try:
        hub_state.TTS_CFG = cfg_path
        tts_sync.STATE_FILE = os.path.join(tmp, "tts_sync_state.json")
        _reset()

        ckpt = _file(tmp, "model-e10.ckpt")
        pth = _file(tmp, "model_e10.pth")
        _write_cfg(cfg_path, {"gpt_path": ckpt, "sovits_path": pth})
        _reset()

        # 1) 只认真实存在的文件：插件里填错路径不能把 9880 弄挂
        targets = tts_sync._targets()
        check("两个权重都在", targets == {"gpt_path": ckpt, "sovits_path": pth}, str(targets))
        _write_cfg(cfg_path, {"gpt_path": ckpt, "sovits_path": os.path.join(tmp, "没有这个文件.pth")})
        _reset()
        check("坏路径被跳过", list(tts_sync._targets()) == ["gpt_path"], str(tts_sync._targets()))
        _write_cfg(cfg_path, {"gpt_path": ckpt, "sovits_path": pth})
        _reset()

        # 2) 首次比对：两个端点各换一次，写状态，返回 applied
        calls: list[tuple[str, str]] = []

        def fake_post(endpoint: str, path: str) -> tuple[bool, str]:
            calls.append((endpoint, path))
            return True, "ok"

        ident = {"pid": 111, "started": 1000.0}
        result = tts_sync.ensure_model(lambda: ident, fake_post)
        check("首次会换权重", result.get("changed") is True, str(result))
        check("换的是 GPT 权重", ("set_gpt_weights", ckpt) in calls, str(calls))
        check("换的是 SoVITS 权重", ("set_sovits_weights", pth) in calls, str(calls))
        state = tts_sync._load_json(tts_sync.STATE_FILE)
        check("记下 9880 身份", state.get("identity") == ident, str(state.get("identity")))
        check("记下文件指纹", set(state.get("sig") or {}) == {"gpt_path", "sovits_path"}, str(state.get("sig")))

        # 3) 第二次比对：身份和指纹都没变，什么都不做
        calls.clear()
        result = tts_sync.ensure_model(lambda: ident, fake_post)
        check("没变化就跳过", result.get("reason") == "已同步" and not calls, f"{result} {calls}")

        # 4) 9880 重启（pid/启动时间变了）：再换一次
        calls.clear()
        result = tts_sync.ensure_model(lambda: {"pid": 222, "started": 2000.0}, fake_post)
        check("9880 重启后会重换", result.get("changed") is True and len(calls) == 2, f"{result} {calls}")

        # 5) 换权重失败：不写「已同步」，把原因带回去（下次打开控制台还会比）
        before = tts_sync._load_json(tts_sync.STATE_FILE)

        def boom(endpoint: str, path: str) -> tuple[bool, str]:
            return False, "connection refused"

        result = tts_sync.ensure_model(lambda: {"pid": 333, "started": 3000.0}, boom)
        check("失败有原因", "connection refused" in str(result.get("error")), str(result))
        check("失败不写状态", tts_sync._load_json(tts_sync.STATE_FILE) == before, "状态被覆盖了")

        # 6) 正在合成语音时不动权重，免得直播间声音被切
        hub_state.TTS_ACTIVE["count"] = 1
        try:
            result = tts_sync.ensure_model(lambda: {"pid": 444, "started": 4000.0}, fake_post)
        finally:
            hub_state.TTS_ACTIVE["count"] = 0
        check("合成中先不动", result.get("changed") is False, str(result))

        # 7) 启动那次只跑一遍：_run_once 调一次 ensure_model 就返回，没有 while True
        ran: list[int] = []
        wait_backup, ensure_backup = tts_sync._wait_ready, tts_sync.ensure_model
        tts_sync._wait_ready = lambda deadline: True
        tts_sync.ensure_model = lambda *a, **k: (ran.append(1), {"changed": False})[1]
        try:
            tts_sync._run_once()
        finally:
            tts_sync._wait_ready, tts_sync.ensure_model = wait_backup, ensure_backup
        check("启动只比一次", ran == [1], str(ran))

        # 8) 等不到 9880（比如被关掉）：这次跳过并留一条 warning，不阻塞控制台
        tts_sync._wait_ready = lambda deadline: False
        try:
            result = tts_sync._run_once()
        finally:
            tts_sync._wait_ready = wait_backup
        check("等不到 9880 就跳过", result.get("changed") is False and "9880" in str(result.get("reason")), str(result))

        # 9) start() 幂等：重复调用不会起第二条线程
        hit: list[float] = []
        run_backup = tts_sync._run_once
        tts_sync._run_once = lambda: (hit.append(time.time()), {"changed": False})[1]
        try:
            tts_sync.start()
            tts_sync.start()
            time.sleep(0.3)
        finally:
            tts_sync._run_once = run_backup
        check("只起一条同步线程", len(hit) == 1, f"跑了 {len(hit)} 次")

        # 10) 状态接口：能看出插件选了什么、规则是「只比一次」
        info = tts_sync.status()
        check("状态里有目标模型", set(info.get("model", {}).get("targets") or {}) == {"gpt_path", "sovits_path"}, str(info))
        check("状态说明只比一次", "一次" in str(info.get("rule")), str(info.get("rule")))

        # 11) 这次改动确实把「按关键词换音色」摘掉了，不是只关开关
        check("hub_state 不再提供情绪参数", not hasattr(hub_state, "tts_params_for"), "还在")
        check("开关项已删除", "voice.tts_emotion" not in features.DEFAULT, str(sorted(features.DEFAULT)))
        check("增益文件不再被写", not hasattr(tts_sync, "GAIN_FILE"), "还在")
    finally:
        hub_state.TTS_CFG = cfg_backup
        tts_sync.STATE_FILE = state_backup
        _reset()

    # 12) 本机装了插件时：插件选的两个权重真的在磁盘上
    if os.path.exists(cfg_backup):
        hub_state.TTS_CFG = cfg_backup
        _reset()
        try:
            real = tts_sync._targets()
            check("真实配置有模型", bool(real), "没读到 model 段")
            bad = [path for path in real.values() if not os.path.isfile(path)]
            check("真实权重文件都在", not bad, f"缺失：{bad}")
            print(f"  真实模型：{[os.path.basename(p) for p in real.values()]}")
        finally:
            hub_state.TTS_CFG = cfg_backup
            _reset()

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"模型同步测试：{len(failures)} 项失败")
        return 1
    print("模型同步测试：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
