"""打包清单与路径的测试：services/ 少一个文件，装到别人机器上就起不来。

这组测试守两件事：
1. ``lib/pack_manifest.py`` 算出来的 services/ 清单必须覆盖所有被 import 的本地模块
   （以前手写清单漏过 hub_handlers_*，包里 import hub 直接崩）。
2. ``lib/apppaths.py`` 在打包版（``sys.frozen``）下必须把可写目录、资源目录、
   服务目录、解释器分开解析——打包版拿 exe 当解释器是错的。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import apppaths, pack_manifest

# 打包时漏掉任何一个，services/ 里的服务就 import 失败
MUST_HAVE = (
    "hub.py",
    "hub_handlers_media.py",
    "hub_handlers_controls.py",
    "hub_state.py",
    "media_watch.py",
    "viewer_engage.py",
    "stardew_names.py",
    "start_services.py",
    "hub_supervisor.ps1",
    "player_float.py",
    "对话面板.py",
    "lib/__init__.py",
    "lib/apppaths.py",
    "lib/settings.py",
    "logger.py",
)


def check_manifest() -> None:
    files = pack_manifest.service_files(ROOT)
    assert files == sorted(set(files)), "清单必须去重且有序"
    assert files == pack_manifest.service_files(ROOT), "同样的输入必须算出同样的清单"
    missing = [name for name in MUST_HAVE if name not in files]
    assert not missing, f"services/ 清单缺文件：{missing}"
    for rel in files:
        assert os.path.isfile(os.path.join(ROOT, rel)), f"清单里有不存在的文件：{rel}"
    # 薄壳之后界面代码也要进包（改了热生效），构建工具本身不进
    for name in ("控制台.py", "console_dialogs.py", "console_helpers.py"):
        assert name in files, f"界面模块必须进包（薄壳要从包根加载）：{name}"
    entries = [os.path.basename(path) for path in pack_manifest.entry_scripts(ROOT)]
    for name in sorted(pack_manifest.EXCLUDE_MODULES):
        assert name not in entries, f"构建工具不该被当成入口：{name}"
    assert "build.py" not in files and "launcher.py" not in files, "构建工具不该进包"
    assert "hub.py" in entries and "start_services.py" in entries, "服务入口没被收进来"
    # 薄壳 exe 看不到项目代码，标准库子模块要显式收进 exe
    stdlib = pack_manifest.stdlib_imports(ROOT)
    for need in ("urllib.request", "urllib.parse", "json", "threading", "sqlite3"):
        assert need in stdlib, f"标准库清单漏了 {need}，薄壳 exe 会 ModuleNotFoundError"


def check_apppaths_frozen() -> None:
    import tempfile

    old_exe = sys.executable
    old_meipass = getattr(sys, "_MEIPASS", None)
    with tempfile.TemporaryDirectory() as tmp:
        pkg = os.path.join(tmp, "大肥鱼直播控制台")
        fake_exe = os.path.join(pkg, "大肥鱼直播控制台.exe")
        fake_meipass = os.path.join(pkg, "_internal")
        os.makedirs(fake_meipass)
        try:
            sys.frozen = True
            sys.executable = fake_exe
            sys._MEIPASS = fake_meipass
            assert apppaths.app_dir() == pkg, "打包版可写目录必须是 exe 所在目录"
            assert apppaths.services_dir() == pkg, "服务脚本和 exe 同目录（不再放 services/）"
            assert apppaths.packaged() is True, "打包版必须被识别出来（决定用 conhost 还是 wt 标签）"
            assert apppaths.res_dir() == fake_meipass, "旁边没有 assets 时用解包目录"
            # 服务和控制台共用一份 assets：exe 旁边有就直接用它
            os.makedirs(os.path.join(pkg, "assets"))
            assert apppaths.res_dir() == pkg, "exe 旁边有 assets 时应共用，不读 _internal"
            interpreter = apppaths.python_exe()
            assert interpreter != fake_exe, "打包版不能拿控制台 exe 当 Python 解释器"
            assert interpreter, "解释器不能是空字符串"
            assert "\\windowsapps\\" not in os.path.abspath(interpreter).lower(), \
                "不能选微软商店的 python.exe 占位（跑它只会弹商店）"
        finally:
            try:
                del sys.frozen
            except AttributeError:
                pass
            sys.executable = old_exe
            if old_meipass is None:
                try:
                    del sys._MEIPASS
                except AttributeError:
                    pass
            else:
                sys._MEIPASS = old_meipass


def check_apppaths_source() -> None:
    assert apppaths.frozen() is False, "源码态不该被识别成打包版"
    assert apppaths.packaged() is False, "源码目录里没有 _internal，不该当成打包版"
    assert apppaths.app_dir() == ROOT
    assert apppaths.services_dir() == ROOT
    assert apppaths.res_dir() == ROOT
    assert apppaths.python_exe().lower().endswith(("python.exe", "python", "pythonw.exe"))


def check_voice_ffplay() -> None:
    import tempfile
    from pathlib import Path

    import build_portable

    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "_vendor" / "ffmpeg" / "bin"
        source.mkdir(parents=True)
        (source / "ffplay.exe").write_bytes(b"ffplay")
        original = build_portable.ROOT
        build_portable.ROOT = Path(tmp)
        try:
            build_portable.copy_vendor(Path(tmp) / "out")
        finally:
            build_portable.ROOT = original
        assert (Path(tmp) / "out" / "_deps" / "ffmpeg" / "bin" / "ffplay_voice.exe").read_bytes() == b"ffplay"


def check_update_matches_portable() -> None:
    import make_update_package

    root = make_update_package.PORTABLE
    packaged = {
        path.relative_to(root).as_posix()
        for path in list(root.glob("*.py")) + list((root / "lib").glob("*.py"))
    }
    update = {rel for _path, rel in make_update_package.collect()
              if rel.endswith(".py")}
    assert update == packaged, f"更新包与主包的代码文件不一致：{sorted(update ^ packaged)}"


def main() -> int:
    check_manifest()
    check_apppaths_source()
    check_apppaths_frozen()
    check_voice_ffplay()
    check_update_matches_portable()
    print(f"PASS 打包清单：{len(pack_manifest.service_files(ROOT))} 个文件进 services/，"
          "路径与解释器在打包态解析正确，语音播放器随包")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
