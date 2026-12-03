"""绿色版打包：Python 运行时 + 全部依赖进包，目标机不需要装 Python。

用法：
    python -X utf8 build_portable.py            # 产物 <仓库同级>/交付/大肥鱼直播控制台
    python -X utf8 build_portable.py --prune-qt # 顺便裁剪 PySide6（只在第一次/依赖变了时做）

产物结构（见 docs/打包方案-2026-11-06-重做.md）：

    大肥鱼直播控制台\\
    ├─ 大肥鱼直播控制台.exe   ← 启动器（PyInstaller 小壳，第四轮做；本轮先用 runtime 起）
    ├─ runtime\\              ← 自带 Python 3.12 + site-packages
    ├─ 控制台.py hub.py …     ← 业务代码，明文，可热改
    ├─ lib\\  assets\\  _vendor\\
    ├─ models\\（可选）  data\\  logs\\
    └─ 使用说明.txt  版本.txt

为什么不把业务代码塞进 exe：改一行就要重打，且 PyInstaller 的 FrozenImporter
会压过 sys.path，热改失效（旧方案已经踩过，见 docs/交接-2026-11-06-打包优化策略.md）。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = os.environ.get("PACK_NAME") or "大肥鱼直播控制台"
DIST = ROOT.parent / "交付"     # 产物放仓库外：以前塞在仓库里，一个包 3.6 GB，
                                          # git 状态和目录都变得难分辨（2026-11-12 清理）
VENDOR_RUNTIME = ROOT / "vendor" / "runtime-base"
SITE = VENDOR_RUNTIME / "Lib" / "site-packages"

# 运行时里一律不要的目录：pip 的入口脚本、缓存
RUNTIME_DROP = ("Scripts", "__pycache__")


def stamp_files(target: Path):
    excluded = ("runtime/", "_vendor/", "third_party/", "backups/", "data/",
                "logs/", "updates/", "tests/", ".git/")
    for path in sorted(target.rglob("*.py")):
        rel = path.relative_to(target).as_posix()
        if rel.startswith(excluded):
            continue
        if rel.startswith("_deps/") and not rel.startswith("_deps/netease-api/"):
            continue
        if "/libs_web/" in rel:
            continue
        yield path


# 自检清单：包做完必须能 import 这些，缺一个就算打包失败（不许「打包成功、跑起来缺件」）
REQUIRED_IMPORTS = [
    # 桌宠设置页要读系统钥匙串：keyring 缺 jaraco 会导入失败，设置窗直接打不开
    "keyring", "jaraco.context", "jaraco.functools", "win32ctypes",
    "PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets", "PySide6.QtSvg",
    "google.protobuf", "numpy", "psutil", "requests", "yaml",
    "PIL", "mss", "sounddevice", "sherpa_onnx", "onnxruntime",
    "aiohttp", "rapidfuzz", "ahocorasick", "pypinyin", "comtypes",
    "betterproto", "websocket", "py_mini_racer",
    "win32api", "win32file", "win32event",
    "sqlite3", "urllib.request", "ctypes.wintypes", "asyncio", "json",
]

PTH = """python312.zip
.
..
Lib\\site-packages
import site
"""

USAGE = """大肥鱼直播控制台（绿色版）
============================

一、启动
  双击「大肥鱼直播控制台.vbs」。
  不用装 Python，也不用 pip install——运行环境就在 runtime\\ 目录里，整包一起拷贝即可。
  为什么不是 exe：exe 没签名会被 Windows 拦成「未知发布者」，而这个包根本不需要 exe，
  vbs 直接调包里的 pythonw，既不弹警告也不闪黑框。
  起不来时双击「启动-排错用.bat」，它带控制台，能看到报错。

二、目录
  runtime\\  自带 Python 与依赖，不要删、不要改
  assets\\   图标、字体
  models\\   只有一个 silero_vad.onnx（麦克风断句）；识别全走云端 STT，不随包
  data\\     账号、设置、账本、事件记录。升级时整个目录保留
  logs\\     日志

三、服务
  界面右下角「启动服务」。
  可选组件（语音合成、翻唱、RVC、网易云接口、QQ 端、桌宠）各带各的环境，
  第一次用要在「设置 → 依赖路径」里指一下装在哪；没装的会显示「未安装」。

四、改代码
  本目录的 .py 都是明文，改完关掉控制台重开就生效，不需要重新打包。

五、出问题看哪
  data\\launcher.log   启动失败的原因
  data\\runtime.log    运行日志
  data\\watchdog.log   守护拉起/重启服务的过程
  data\\console.log    每次点按钮的动作流水

六、关于签名
  没有 exe 就没有签名问题；如果以后要出 exe（比如做安装包），
  需要买代码签名证书（OV 约每年一两千，EV 更贵且要硬件 U 盾），
  自签名只能本机信任、换台机器照样弹。详见 docs/打包方案-2026-11-06-重做.md。

七、点歌、唱歌与次数
  「点歌 / 播放 / 想听」只放原曲，不扣唱歌次数。
  「唱 / 翻唱」生成翻唱。开启「唱歌礼物」时，排队先冻结一次；成功唱完才扣一次，
  翻唱准备失败、下载/播放失败、取消、跳过或降级原曲都会解除冻结，不扣次数。
  「唱歌费用（最小礼物单位）」按整数累计，礼物零头继续保留。关闭唱歌礼物只停止之后扣费，
  不会清空已有余额。查询剩余次数时只显示文字，不朗读；批量礼物和限流提示默认不朗读。
  次数、冻结和迁移记录保存在 data\\live_state.db，旧 gift_credits.json 保留作回滚依据。


八、主题、窗口与正常退出
  在「设置 → 主题与外观」或标题栏的主题按钮里，可以切换「月之亮面 / 月之暗面 / 跟随系统」。
  跟随系统会按 Windows 当前的亮色/暗色设置选择主题；切换后不需要重启控制台。
  设置、向导、主题、歌单、记账、登录等窗口现在共用同一套外观；输入框、按钮、下拉和步进器样式一致。
  主题设置里可以调整强调色、对话字号和悬浮窗背景，保存后生效。
  控制台右上角的 × 只是隐藏到托盘，不是退出；要真正退出，请右键任务栏右下角的托盘图标，选「退出程序」。
  关闭设置、主题等二级窗口，请用该窗口自己的关闭按钮或「取消」，不要用主窗口的 × 代替退出。
"""

LAUNCHER_VBS = """' 大肥鱼直播控制台 启动器（绿色版）
' 用 Windows 自带的 WScript 起包内 Python，不生成 exe：
' 1) 不会弹「未知发布者 / 无法验证发布者」——那个提示只针对 exe/msi；
' 2) 不闪黑框（窗口模式 0）；
' 3) 包换目录也能用，路径全部按本文件所在目录算。
Option Explicit

Dim fso, shell, base, py, launcher, cmd, q
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
q = Chr(34)

base = fso.GetParentFolderName(WScript.ScriptFullName)
py = base & "\\runtime\\pythonw.exe"
launcher = base & "\\launcher.py"

If Not fso.FileExists(py) Then
    MsgBox "找不到 runtime\\pythonw.exe，这个包不完整。" & vbCrLf & vbCrLf & _
           "请把整个文件夹一起拷贝，不要只拿其中几个文件。", 16, "大肥鱼直播控制台"
    WScript.Quit 1
End If

If Not fso.FileExists(launcher) Then
    MsgBox "找不到 launcher.py，这个包不完整。" & vbCrLf & vbCrLf & _
           "请重新解压完整的包。", 16, "大肥鱼直播控制台"
    WScript.Quit 1
End If

shell.CurrentDirectory = base
cmd = q & py & q & " " & q & launcher & q
shell.Run cmd, 0, False
"""

LAUNCHER_BAT = """@echo off
rem 排错用的启动器：有黑框，报错能看见。正常双击请用 .vbs
chcp 936 >nul
cd /d "%~dp0"
if not exist "runtime\\pythonw.exe" (
    echo [错误] 找不到 runtime\\pythonw.exe，这个包不完整。
    pause
    exit /b 1
)
echo 正在启动大肥鱼直播控制台...
"runtime\\pythonw.exe" launcher.py
if errorlevel 1 (
    echo.
    echo [启动失败] 看 data\\launcher.log 里的原因。
    pause
)
"""


def write_launchers(target: Path) -> None:
    """写双击入口：vbs（无警告无黑框）和 bat（排错用）。

    为什么不做 exe：未签名的 exe 会被 Windows 拦成「未知发布者」，
    而签名证书要花钱；vbs 调包里的 pythonw 完全没这个问题。
    编码必须是 GBK——wscript/cmd 按系统 ANSI 读，UTF-8 的中文会乱码。
    """
    (target / "大肥鱼直播控制台.vbs").write_bytes(LAUNCHER_VBS.encode("gbk"))
    (target / "启动-排错用.bat").write_bytes(LAUNCHER_BAT.encode("gbk"))


def log(message: str) -> None:
    print(message, flush=True)


def check_runtime() -> None:
    if not (VENDOR_RUNTIME / "python.exe").is_file():
        raise SystemExit(
            f"缺少自带运行时：{VENDOR_RUNTIME}\n"
            "先把它准备好（方案文档第三节）：\n"
            "  1. 解压 python-3.12.x-embed-amd64.zip 到 vendor\\runtime-base\n"
            "  2. 写 python312._pth：python312.zip / . / Lib\\site-packages / import site\n"
            "  3. 用本机同版本 Python 执行 pip install --target "
            "vendor\\runtime-base\\Lib\\site-packages -r requirements.txt")


def prune_qt() -> float:
    """删掉 PySide6 里用不到的模块与翻译，返回省下的 MB。

    控制台只用 QtCore/QtGui/QtWidgets/QtSvg。实测能省掉 WebEngine 的 147MB、
    Quick/Qml 的 20MB、translations 的 48MB、多媒体与 3D 的约 30MB。
    """
    qt = SITE / "PySide6"
    if not qt.is_dir():
        return 0.0
    before = sum(f.stat().st_size for f in qt.rglob("*") if f.is_file())

    for folder in ("qml", "metatypes", "include", "typesystems", "scripts", "doc", "support"):
        target = qt / folder
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)

    keep_tr = ("qt_zh_CN.qm", "qtbase_zh_CN.qm")
    translations = qt / "translations"
    if translations.is_dir():
        for item in translations.iterdir():
            if item.is_file() and not item.name.endswith(keep_tr):
                item.unlink(missing_ok=True)

    keywords = (
        "WebEngine", "WebChannel", "WebView", "WebSockets", "Quick", "Qml", "Pdf",
        "Designer", "ShaderTools", "3D", "Multimedia", "SpatialAudio", "Charts",
        "DataVisualization", "Graphs", "Sql", "Test", "Bluetooth", "Nfc",
        "SerialPort", "SerialBus", "Positioning", "Sensors", "TextToSpeech", "Help",
        "StateMachine", "Scxml", "Concurrent", "PrintSupport", "RemoteObjects",
        "VirtualKeyboard", "Xml", "NetworkAuth", "HttpServer", "Coap", "Grpc",
        "Location", "avcodec", "avformat", "avutil", "swresample", "swscale",
        "QtOpenGL", "QtNetwork",
    )
    for item in qt.rglob("*"):
        if not item.is_file():
            continue
        if item.name == "opengl32sw.dll":  # 没有显卡时的软件渲染后备，留着
            continue
        if any(key in item.name for key in keywords):
            item.unlink(missing_ok=True)

    keep_plugins = {"platforms", "imageformats", "iconengines", "styles", "generic", "tls"}
    plugins = qt / "plugins"
    if plugins.is_dir():
        for item in plugins.iterdir():
            if item.is_dir() and item.name not in keep_plugins:
                shutil.rmtree(item, ignore_errors=True)

    after = sum(f.stat().st_size for f in qt.rglob("*") if f.is_file())
    return (before - after) / (1024 * 1024)


def copy_runtime(target: Path) -> None:
    dest = target / "runtime"
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(VENDOR_RUNTIME, dest,
                    ignore=shutil.ignore_patterns(*RUNTIME_DROP, "*.pyc"))
    (dest / "python312._pth").write_text(PTH, encoding="ascii")


def copy_app(target: Path) -> int:
    sys.path.insert(0, str(ROOT))
    from lib.pack_manifest import ASSET_DIRS, service_files

    files = service_files(str(ROOT))
    copied = 0
    for rel in files:
        source = ROOT / rel
        if not source.is_file():
            continue
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)
        copied += 1

    for name in ASSET_DIRS:
        source = ROOT / name
        if source.is_dir():
            shutil.copytree(source, target / name, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("VERSION", "requirements.txt"):
        source = ROOT / name
        if source.is_file():
            shutil.copy2(source, target / name)
    # 启动器要进包：绿色版用它来起控制台（记录 launcher.log、失败弹框）。
    # 它不在 service_files 里（那份清单排除了构建工具和它自己），单独拷。
    launcher = ROOT / "launcher.py"
    if launcher.is_file():
        shutil.copy2(launcher, target / "launcher.py")
        copied += 1
    (target / "使用说明.txt").write_text(USAGE, encoding="utf-8")
    write_launchers(target)
    return copied


def copy_vendor(target: Path) -> None:
    """采集库 + 桌宠：都不在仓库里，从上一级的 _vendor 带进来。"""
    for base in (ROOT.parent, ROOT):
        source = base / "_vendor" / "DouyinLiveWebFetcher"
        if source.is_dir():
            dest = target / "_vendor" / "DouyinLiveWebFetcher"
            shutil.copytree(source, dest, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"))
            log("已带上抖音采集库：_vendor/DouyinLiveWebFetcher")
            break
    else:
        log("⚠ 没找到 _vendor/DouyinLiveWebFetcher：抖音弹幕采集会起不来")

    # 桌宠随包（2026-11-12 起）：程序本体 + characters/ 角色包。
    # 角色包放 characters/ 而不是 assets/characters/：桌宠的发现链把
    # 「exe 同目录 / cwd 下的 characters/」排第一，优先级高于 %APPDATA%，
    # 这样换台机器也能直接加载，不必先下 1.4 GB。
    for base in (ROOT.parent, ROOT):
        pet = base / "_vendor" / "dsh-pet"
        if pet.is_dir():
            dest = target / "_vendor" / "dsh-pet"
            shutil.copytree(
                pet, dest, dirs_exist_ok=True,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git",
                                              "*.log", "*.log.*"))
            size = sum(f.stat().st_size for f in dest.rglob("*") if f.is_file())
            log(f"已带上桌宠：_vendor/dsh-pet（{size / 1024 ** 3:.2f} GB，含 characters/ 角色包）")
            break
    else:
        log("⚠ 没找到 _vendor/dsh-pet：桌宠会起不来")

    # ffmpeg / ffplay 随包（2026-11-12）：播放音乐、转码都要它。
    # 放 _deps/ffmpeg/bin，由 lib/settings 在启动时加进 PATH，
    # 库里所有 "ffmpeg"/"ffplay" 调用就都能找到，不用逐个改调用点。
    for base in (ROOT.parent, ROOT):
        ff = base / "_vendor" / "ffmpeg"
        if ff.is_dir():
            dest = target / "_deps" / "ffmpeg"
            shutil.copytree(ff, dest, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            voice = dest / "bin" / "ffplay_voice.exe"
            if not voice.is_file():
                shutil.copy2(ff / "bin" / "ffplay.exe", voice)
            size = sum(f.stat().st_size for f in dest.rglob("*") if f.is_file())
            log(f"已带上 ffmpeg：_deps/ffmpeg（{size / 1024 ** 2:.0f} MB）")
            break
    else:
        log("⚠ 没找到 _vendor/ffmpeg：音乐播放会退回系统 PATH 里的 ffplay")


    # 网易云接口随包（2026-11-12 起）：它是「点歌」的唯一来源——直链 /song/url/v1、
    # 搜索 /search、歌单、歌词 /lyric 全在它上面；酷狗只能兜底直链。
    # 目录自带 node-v22.14.0-win-x64\node.exe（start.ps1 里优先找它），
    # 所以整棵拷过去就能跑，不需要用户另装 Node。
    for base in (ROOT.parent, ROOT, ROOT.parent / "_vendor", ROOT / "_vendor"):
        source = base / "netease-api"
        if not source.is_dir():
            continue
        dest = target / "_deps" / "netease-api"
        shutil.copytree(
            source, dest, dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(
                "node.zip",           # 34.9 MB，node 已经解压好了
                "logs", ".tmp",       # 运行期产生，不该随包
                "npm-install*.log",
                "__pycache__", "*.pyc", ".git"))
        size = sum(f.stat().st_size for f in dest.rglob("*") if f.is_file())
        log(f"已带上网易云接口：_deps/netease-api（{size / 1024 ** 2:.0f} MB，自带 node）")
        break
    else:
        log("⚠ 没找到 netease-api：点歌会退化成只有酷狗直链兜底")


def self_check(target: Path) -> bool:
    """用产物里的 python 真跑一遍导入，干净环境（-E -s 不读本机的包）。"""
    python = target / "runtime" / "python.exe"
    env = dict(os.environ)
    env["PATH"] = str(target / "runtime" / "Lib" / "site-packages" / "PySide6") + os.pathsep + env.get("PATH", "")
    for name in ("PYTHONPATH", "PYTHONHOME"):
        env.pop(name, None)
    code = (
        "import importlib,sys\n"
        "bad=[]\n"
        f"for n in {REQUIRED_IMPORTS!r}:\n"
        "    try: importlib.import_module(n)\n"
        "    except Exception as e: bad.append((n,type(e).__name__,str(e)[:120]))\n"
        "print('FAIL_COUNT', len(bad))\n"
        "for n,t,m in bad: print('  MISSING', n, t, m)\n"
        "sys.exit(1 if bad else 0)\n"
    )
    proc = subprocess.run([str(python), "-E", "-s", "-X", "utf8", "-c", code],
                          cwd=str(target), env=env, capture_output=True, text=True, check=False,
                          encoding="utf-8", errors="replace")
    print(proc.stdout.strip())
    if proc.returncode != 0:
        print(proc.stderr.strip()[-800:])
    return proc.returncode == 0


def size_of(path: Path) -> float:
    total = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    return total / (1024 * 1024)


# 从旧包搬运行数据时要跳过的东西：
# - tmp/：临时文件，本机旧包里一个人占了 92MB，全是没用的中间产物
# - *.pid / *.lock：进程号与单实例锁，搬过去会让新包以为旧进程还活着
DATA_SKIP_DIRS = {"tmp"}
DATA_SKIP_PATTERNS = ("*.pid", "*.lock", "*.pyc", "*.log.1", "*.log.2")


def carry_data(target: Path, source: str) -> int:
    """把旧包的 data/ 搬进新包（升级时不能丢账号、账本、好感度）。

    只排除临时文件和进程锁：日志留着，出问题还能翻。
    """
    import fnmatch

    if not source:
        return 0
    src = Path(source)
    if not src.is_dir():
        log(f"⚠ 要搬的运行数据不存在：{src}")
        return 0
    dest = target / "data"
    dest.mkdir(parents=True, exist_ok=True)
    copied = 0
    for base, dirs, files in os.walk(src):
        rel = os.path.relpath(base, src)
        if rel == ".":
            dirs[:] = [d for d in dirs if d not in DATA_SKIP_DIRS]
        for name in files:
            if any(fnmatch.fnmatch(name, pattern) for pattern in DATA_SKIP_PATTERNS):
                continue
            out_dir = dest if rel == "." else dest / rel
            out_dir.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(os.path.join(base, name), out_dir / name)
                copied += 1
            except OSError as error:
                log(f"  跳过 {name}：{error}")
    return copied


def main(argv: list) -> int:
    check_runtime()
    if "--prune-qt" in argv:
        freed = prune_qt()
        log(f"已裁剪 PySide6：省 {freed:.1f} MB")

    data_from = ""
    if "--data-from" in argv:
        index = argv.index("--data-from")
        if index + 1 < len(argv):
            data_from = argv[index + 1]

    target = DIST / NAME
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)

    log("复制运行时…")
    copy_runtime(target)
    log("复制业务代码…")
    copied = copy_app(target)
    log(f"  已拷 {copied} 个脚本")
    copy_vendor(target)
    for name in ("data", "logs", "models"):
        (target / name).mkdir(exist_ok=True)
    # VAD 模型必须随包：mic_listen 只认 models\silero_vad.onnx（0.6 MB）。
    # 以前整个 models\ 是手工拷进来的，干净构建就会漏，麦克风断句直接失效；
    # 四套本地 ASR 大模型（qwen3/sensevoice/paraformer/zipformer，合计 1.4 GB）
    # 在 2026-11-10 全面转云端 STT 后已废弃，不再随包（mic_listen.py 头注释可证）。
    vad_model = ROOT / "models" / "silero_vad.onnx"
    if vad_model.is_file():
        shutil.copy2(vad_model, target / "models" / "silero_vad.onnx")
        log("已带上 VAD 模型：models/silero_vad.onnx")
    else:
        log("⚠ 没找到 models/silero_vad.onnx：麦克风断句会失效")

    if data_from:
        carried = carry_data(target, data_from)
        log(f"  已搬运行数据 {carried} 个文件（来自 {data_from}）")

    log("自检：用包里的 python 导入依赖…")
    ok = self_check(target)

    mb = size_of(target)
    log(f"\n产物体积：{mb:.1f} MB")
    log(f"产物目录：{target}")
    if not ok:
        log("❌ 自检失败：有依赖没进包，先补 requirements 再打包")
        return 1
    # P7：发布包不允许带任何运行数据/密钥；扫到就中止（2026-11-11）
    data_dir = target / "data"
    if data_dir.is_dir():
        for item in data_dir.iterdir():
            if item.name in (".gitkeep", "emotes.json"):
                continue
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()
        log("已清空 data/（只留 emotes.json）")
    bad = []
    import re as _re
    secret = _re.compile(r"sk-[A-Za-z0-9]{10,}|MUSIC_U=[A-Za-z0-9]{20,}")
    for path in target.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in (".py", ".json", ".yaml", ".txt", ".md", ".ps1", ".bat"):
            continue
        if "runtime" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if secret.search(text):
            bad.append(str(path.relative_to(target)))
    if bad:
        raise SystemExit("包里有疑似密钥，打包中止：" + "、".join(bad[:5]))
    log("密钥扫描通过（0 命中）")
    # 版本戳：记录每个代码文件的 sha1，控制台启动时比对，混用能看出来（W7）
    import hashlib
    import json as _json
    stamp = {}
    for path in stamp_files(target):
        rel = path.relative_to(target).as_posix()
        stamp[rel] = hashlib.sha1(path.read_bytes()).hexdigest()[:12]
    (target / "version_stamp.json").write_text(
        _json.dumps({"version": (target / "VERSION").read_text(encoding="utf-8-sig").strip(),
                     "files": stamp}, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"版本戳已写：{len(stamp)} 个文件")

    # 给用户一个明确的放更新包的位置（私有仓库用户只能走本地更新包）
    updates_dir = target / "updates"
    updates_dir.mkdir(exist_ok=True)
    (updates_dir / "放更新包到这里.txt").write_text(
        "把 update-<版本>.zip 放进这个文件夹，控制台「设置 → 检查更新」就能发现。\n"
        "也可以直接放到程序根目录并改名 update.zip。\n", encoding="utf-8")
    log("✅ 自检通过：包里的运行时能导入全部核心依赖")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
