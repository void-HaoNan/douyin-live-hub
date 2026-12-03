"""换台电脑的底线：代码里不许再写死本机绝对路径，没指路就显示「未设置」而不是硬起。

2026-11-10（1.1.94）：`path.*` 默认值全清空，`console_helpers` / `start_services` /
`watchdog` / `tts_launch` / `song_bridge` 等处的 `C:\\...`、`D:\\...` 兜底一并删掉。
这个测试做两件事：
1. 静态扫一遍仓库里的 .py，出现新的盘符绝对路径就报（白名单里只剩历史遗留的几处）；
2. 把「设置读不到」模拟出来，确认服务被标成「未设置」而不是拿空路径去起进程。
"""

from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import console_helpers
import start_services
import watchdog
from lib import paths, settings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 允许保留盘符的地方：都不是「服务安装路径」，而是本机特定工具/兼容兜底
WHITELIST = {
    # 打包解释器找不到时的历史兜底：扫系统里装的 Python3*
    "lib\\apppaths.py": r"C:\Python3*",
    # 仓库同步工具，本机专用，不随交付包走（也不用跑）
    "deploy_sync.py": r"C:\Users\21903\data\plugins",
    # 星露谷游戏安装目录的默认值，可用环境变量 STARDEW_DIR 覆盖
    "lib\\stardew_bridge.py": r"D:\Program Files (x86)\Steam",
    # 注释里举例说明引号转义，不是真路径
    "console_helpers.py": r"C:\\...",
}

DRIVE = re.compile(r"""[rR]?["']([A-Za-z]:\\)""")

PATH_KEYS = [
    "path.tts_dir",
    "path.netease_dir",
    "path.chorus_dir",
    "path.rvc_dir",
    "path.snowluma_dir",
    "path.astrbot_exe",
    "path.pet_dir",
]


def scan_hardcoded_paths() -> list[str]:
    """列出仓库 .py 里出现盘符绝对路径的位置（每次只报第一处，够定位）。"""
    hits = []
    skip_dirs = {"vendor", "_ref", "runtime", "tests", "__pycache__", ".git", "assets",
                 # 构建产物不是源码：build_portable 会把 _vendor 整棵拷进来，
                 # 里面第三方脚本本来就有盘符路径（2026-11-12 打包时踩到）
                 "dist", "dist-portable", "dist-update", "logs", "backups"}
    for folder, dirs, files in os.walk(ROOT):
        dirs[:] = [name for name in dirs if name not in skip_dirs]
        for name in files:
            if not name.endswith(".py") or name.endswith(".bak") or ".bak-" in name:
                continue
            full = os.path.join(folder, name)
            rel = os.path.relpath(full, ROOT)
            allowed = WHITELIST.get(rel)
            try:
                with open(full, encoding="utf-8") as handle:
                    text = handle.read()
            except OSError:
                continue
            for line_no, line in enumerate(text.splitlines(), 1):
                if not DRIVE.search(line) or "http" in line:
                    continue
                if allowed and allowed in line:
                    continue
                hits.append(f"{rel}:{line_no}: {line.strip()[:100]}")
    return hits


def main() -> int:
    failures = []

    # 1) 静态扫描：新写死盘符就报
    hits = scan_hardcoded_paths()
    if hits:
        failures.append("又写死本机绝对路径了：\n    " + "\n    ".join(hits[:20]))

    # 2) 设置项默认值必须是空串（不然换台电脑又拿着 C:\ 去起服务）
    for key in PATH_KEYS:
        default = settings.SCHEMA[key]["default"]
        if default != "":
            failures.append(f"{key} 默认值应留空，实际 {default!r}")

    # 3) 设置读不到时：paths.get 给空串，服务判定成「未设置」
    original = settings.get
    settings.get = lambda key, *args, **kwargs: ""  # type: ignore[assignment]
    try:
        for name in ("tts_dir", "rvc_dir", "pet_dir", "astrbot_exe", "snowluma_dir"):
            if paths.get(name) != "":
                failures.append(f"没设置时 paths.get({name!r}) 应为空串，实际 {paths.get(name)!r}")
        if console_helpers.missing_path({"needs": "path.tts_dir"}) != "path.tts_dir":
            failures.append("console_helpers.missing_path 没认出缺 path.tts_dir")
        if watchdog.missing_path({"needs": "path.pet_dir"}) != "path.pet_dir":
            failures.append("watchdog.missing_path 没认出缺 path.pet_dir")
    finally:
        settings.get = original  # type: ignore[assignment]

    # 4) 空路径不许起进程：把 _launch/_start_tab 换成「一被调用就记一笔」
    called = []
    originals = {}

    def boom(*args, **kwargs):
        called.append(args)

    for module, attr in ((console_helpers, "log_action"), (watchdog, "_start_tab")):
        originals[(module, attr)] = getattr(module, attr)
        setattr(module, attr, boom)

    original_get = console_helpers._path_setting
    console_helpers._path_setting = lambda key: ""  # type: ignore[assignment]
    original_watchdog_get = watchdog._path_setting
    watchdog._path_setting = lambda key: ""  # type: ignore[assignment]
    try:
        console_helpers._start_or_hint("语音合成", "path.tts_dir",
                                      lambda: called.append("不该起 tts"))
        tts_item = next(item for item in watchdog.SERVICES if item["name"] == "语音合成")
        watchdog.restart(tts_item, force=True)
        if "不该起 tts" in called:
            failures.append("路径没设置却真的去起了语音合成")
        if not called:
            failures.append("路径没设置时应记一条「未设置」日志")
    finally:
        console_helpers._path_setting = original_get  # type: ignore[assignment]
        watchdog._path_setting = original_watchdog_get  # type: ignore[assignment]
        for (module, attr), value in originals.items():
            setattr(module, attr, value)

    # 5) 批量启动清单：需要路径的服务应进 SKIPPED 而不是 TABS
    original_start_get = start_services._path_setting
    start_services._path_setting = lambda key: ""  # type: ignore[assignment]
    start_services.TABS.clear()
    start_services.SKIPPED.clear()
    start_services._build_tabs()
    try:
        skipped_names = " ".join(start_services.SKIPPED)
        for title in ("语音9880", "网易云3003", "RVC7897", "SnowLuma5099"):
            if title not in skipped_names:
                failures.append(f"{title} 在路径没设置时应被跳过，SKIPPED={start_services.SKIPPED}")
        titles = [tab[0] for tab in start_services.TABS]
        for title in ("语音9880", "网易云3003", "RVC7897", "SnowLuma5099"):
            if title in titles:
                failures.append(f"{title} 路径没设置却进了启动清单：{titles}")
    finally:
        start_services._path_setting = original_start_get  # type: ignore[assignment]
        start_services.TABS.clear()
        start_services.SKIPPED.clear()
        start_services._build_tabs()

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("换机默认值测试通过：无写死盘符、默认值为空、未设置不起服务")
    return 0


if __name__ == "__main__":
    sys.exit(main())
