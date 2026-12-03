"""判活不能只看端口：端口被别的程序占着时，marker_strict 必须判成「没在跑」。

背景（2026-11-08）：直播伴侣占了 6185，AstrBot 起不来，但守护只看端口通不通，
一直报「AstrBot 正常」，于是没人去处理端口冲突。
"""
from __future__ import annotations

import json
import os
import socket
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import service_health


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main() -> int:
    failures = []
    port = free_port()
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", port))
    server.listen(1)
    try:
        listening = {"port": port, "marker": "根本不存在的进程"}
        if not service_health.is_up(listening):
            failures.append("普通服务端口通时应该判成在跑（这是旧行为，别改坏）")

        strict = {"port": port, "marker": "根本不存在的进程", "marker_strict": True}
        if service_health.is_up(strict):
            failures.append("marker_strict 时，端口通但进程不在，必须判成没在跑")

        mine = {"marker": os.path.basename(__file__).split(".")[0], "marker_strict": True}
        if not service_health.is_up(mine):
            failures.append("marker_strict 时，自己的进程在跑应判成在跑")

        # 2026-11-09：认中台本体必须是「参数文件名正好是 hub.py」，不是子串。
        # 以前按子串匹配，压测脚本 _burst_hub.py 会被当成中台一起杀掉。
        true_cases = [
            ["runtime\\python.exe", "-X", "utf8", "hub.py"],
            ["D:\\example\\live-console\\runtime\\python.exe", "-X", "utf8", "D:\\example\\live-console\\hub.py"],
            ["python.exe", "HUB.PY"],
            ["python.exe", '"D:\\example\\live-console\\hub.py"'],
        ]
        for argv in true_cases:
            if not service_health.runs_script(argv, "hub.py"):
                failures.append(f"应该认出中台本体：{argv}")
        false_cases = [
            ["python.exe", "-X", "utf8", "_burst_hub.py"],
            ["python.exe", "-X", "utf8", "hub.py.bak"],
            ["python.exe", "-X", "utf8", "hub_supervisor.ps1"],
            ["python.exe", "-c", "import hub"],
            [],
        ]
        for argv in false_cases:
            if service_health.runs_script(argv, "hub.py"):
                failures.append(f"不该认出中台本体：{argv}")
        if service_health.runs_script(["python.exe", "hub.py"], ""):
            failures.append("空脚本名不该匹配任何进程")

        # 2026-11-09：判活/清残留统一走 marker_match，按参数名或目录名整词比对。
        # astrbot 的进程名是 astrbot.exe；网易云的 marker 是目录名 netease-api。
        marker_true = [
            (["python.exe", "-X", "utf8", "api_v2.py"], "api_v2.py"),
            (["C:\\AstrBot\\astrbot.exe", "run"], "astrbot"),
            (["D:\\example\\netease-api\\node\\node.exe", "app.js"],
             "netease-api"),
            (["node.exe", "index.mjs"], "index.mjs"),
        ]
        for argv, marker in marker_true:
            if not service_health.marker_match(argv, marker):
                failures.append(f"应该认出服务进程：{marker} <- {argv}")
        marker_false = [
            (["python.exe", "-X", "utf8", "my_api_v2.py"], "api_v2.py"),
            (["python.exe", "-X", "utf8", "api_v2.py.bak"], "api_v2.py"),
            (["python.exe", "-X", "utf8", "_burst_hub.py"], "hub.py"),
            (["python.exe", "-c", "import astrbot"], "astrbot"),
            (["node.exe", "app.js"], "netease-api"),
        ]
        for argv, marker in marker_false:
            if service_health.marker_match(argv, marker):
                failures.append(f"不该认出服务进程：{marker} <- {argv}")
        if service_health.marker_match(["python.exe", "hub.py"], ""):
            failures.append("空标记不该匹配任何进程")

        # 桌宠是 pythonw -c "…runpy.run_module('pet')…"，命令行里没有文件参数，
        # 只能继续按子串认；它必须在 marker_loose 下才认得出，整词比对认不出。
        pet_argv = ["pythonw.exe", "-X", "utf8", "-c",
                    ("import sys, runpy; sys.path.insert(0, 'D:\\\\pet'); "
                     "runpy.run_module('pet', run_name='__main__')")]
        pet_marker = "run_module('pet'"
        if service_health.marker_match(pet_argv, pet_marker):
            failures.append("桌宠命令行本就没有文件参数，整词比对认不出来才对")
        if not service_health.marker_match(pet_argv, pet_marker, loose=True):
            failures.append("桌宠标记在 loose=True 时必须认得出来，否则每次启动都假报掉线")
    finally:
        server.close()

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"严格判活测试：{len(failures)} 项失败")
        return 1
    print(json.dumps({"ok": True, "port": port}, ensure_ascii=False))
    print("严格判活测试：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
