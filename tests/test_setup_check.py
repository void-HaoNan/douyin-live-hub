"""首次启动自检的回归测试。

探测函数全靠外部状态（文件在不在、端口通不通），所以测试里全部打桩，
重点锁三条容易写错的行为：
1. ``blocked``（比如没 N 卡时的 RVC）**不算缺失** —— 否则「还有 N 项没配好」永远消不掉；
2. 缺 key 要能点名缺哪一个，不是笼统一句「未配置」；
3. 自检只读：check_all 不许写盘，只有 save_state 才落文件。
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import settings
from lib import setup_check as sc


def _fresh_settings(tmp: str) -> None:
    settings.DATA_DIR = tmp
    settings.FILE = os.path.join(tmp, "settings.json")
    settings._cache["mtime"] = None
    settings._cache["data"] = {}


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="setup-check-") as tmp:
        _fresh_settings(tmp)

        # ---- 1. VAD 模型：只在 <包>/models 下找 ----
        sc.apppaths.app_dir = lambda: tmp
        assert sc._probe_vad()["ok"] is False
        os.makedirs(os.path.join(tmp, "models"))
        open(os.path.join(tmp, "models", "silero_vad.onnx"), "w").close()
        assert sc._probe_vad()["ok"] is True

        # ---- 2. 路径类：认关键文件，不是认目录 ----
        # 先桩掉端口探测：本机 9880/3003/6186 可能真的在跑，会把「只有目录」判成就绪
        sc.net.port_open = lambda port, timeout=0.8: False
        tts = os.path.join(tmp, "sovits")
        os.makedirs(tts)
        settings.set("path.tts_dir", tts)
        assert sc._probe_tts()["ok"] is False, "只有目录没有 api_v2.py，不算装好"
        open(os.path.join(tts, "api_v2.py"), "w").close()
        assert sc._probe_tts()["ok"] is True

        netease = os.path.join(tmp, "netease")
        os.makedirs(netease)
        settings.set("path.netease_dir", netease)
        assert sc._probe_netease()["ok"] is False
        open(os.path.join(netease, "start.ps1"), "w").close()
        assert sc._probe_netease()["ok"] is True

        pet = os.path.join(tmp, "pet")
        os.makedirs(os.path.join(pet, "pet"))
        settings.set("path.pet_dir", pet)
        assert sc._probe_pet()["ok"] is True

        # ---- 3. 端口兜底：路径没配但服务在跑，也算就绪 ----
        sc.net.port_open = lambda port, timeout=0.8: port == 6186
        settings.set("path.astrbot_exe", "")
        assert sc._probe_astrbot()["ok"] is True, "6186 在跑就该算就绪"

        # ---- 4. ffmpeg：两个都在才算 ----
        sc.shutil.which = lambda name: "/fake/" + name if name.startswith("ffplay") else None
        got = sc._probe_ffmpeg()
        assert got["ok"] is False and "ffmpeg" in got["detail"], got
        sc.shutil.which = lambda name: "/fake/" + name
        assert sc._probe_ffmpeg()["ok"] is True

        # ---- 5. 密钥检查使用实际模型与识别选择 ----
        import asr_upload
        from lib import llm_pick

        real_validate = asr_upload.validate
        real_chat_conn = llm_pick.chat_conn
        llm_pick.chat_conn = lambda _provider="": {}
        asr_upload.validate = lambda: {"ok": False, "reason": "缺少识别密钥"}
        assert "API Key" in sc._probe_keys()["detail"]
        llm_pick.chat_conn = lambda _provider="": {"key": "test", "model": "test-model"}
        asr_upload.validate = lambda: {"ok": True, "reason": ""}
        assert sc._probe_keys()["ok"] is True, "实际提供商有密钥时不该再报缺 Key"
        settings.set("voice.asr_service", "tencent_asr")
        asr_upload.validate = lambda: {"ok": False, "reason": settings.get("voice.asr_service") + " 缺少密钥"}
        got = sc._probe_keys()
        assert got["ok"] is False and "tencent_asr" in got["detail"], got
        asr_upload.validate = lambda: {"ok": True, "reason": ""}
        assert sc._probe_keys()["ok"] is True
        asr_upload.validate = real_validate
        llm_pick.chat_conn = real_chat_conn

        # ---- 6. 没有 N 卡时 RVC 是 blocked，不是缺失 ----
        no_gpu = sc._probe_rvc(has_gpu=False)
        assert no_gpu["ok"] is False and no_gpu["blocked"] is True
        assert "不需要处理" in no_gpu["fix"], "blocked 项也要说清「不用管」"

        # ---- 7. check_all 汇总：blocked 不进 missing ----
        sc.CHECKS = (
            ("ok1", "好的", lambda: {"ok": True, "detail": "", "fix": ""}),
            ("bad1", "坏的", lambda: {"ok": False, "detail": "缺东西", "fix": "去装"}),
        )
        result = sc.check_all()
        assert result["missing"] == 1, result
        assert result["missing_titles"] == ["坏的"], result
        assert result["ready"] is False
        ids = [i["id"] for i in result["items"]]
        assert "rvc" in ids, "RVC 必须出现在清单里（只是不计入缺失）"
        assert sc.summary(result).startswith("还有 1 项"), sc.summary(result)

        # ---- 8. check_all 本身不写盘 ----
        state_file = os.path.join(tmp, "data", "setup_state.json")
        sc.STATE_FILE = state_file
        assert not os.path.exists(state_file), "check_all 不许写盘"

        # ---- 9. save_state / load_state 往返 ----
        saved = sc.save_state(result)
        assert saved == state_file and os.path.exists(state_file)
        loaded = sc.load_state()
        assert loaded["missing"] == 1, loaded
        assert json.dumps(loaded, ensure_ascii=False)  # 可序列化

        # ---- 10. 文件坏了不能抛 ----
        with open(state_file, "w", encoding="utf-8") as handle:
            handle.write("{不是 json")
        assert sc.load_state() == {}

    print("test_setup_check OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
