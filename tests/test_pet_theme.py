"""M7 桌宠气泡主题：跨进程读取 data/theme_tokens.json 并映射到 console 预设。

只写临时目录；气泡用 offscreen 平台构造，不 show、不写 say.txt、不碰真实配置。
运行：runtime\\python.exe -X utf8 tests\\test_pet_theme.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# 交付包的桌宠是 M7 的集成目标；源码仓库旁的 _vendor 作为后备（同步后同一份）。
PET_ROOT_CANDIDATES = (
    os.environ.get("DSH_PET_ROOT"),
    r"D:\大肥鱼直播控制台\_vendor\dsh-pet",
    os.path.join(os.path.dirname(ROOT), "_vendor", "dsh-pet"),
    os.path.join(ROOT, "_vendor", "dsh-pet"),
)

LIGHT_TOKENS = {
    "appearance": "light",
    "resolved_mode": "light",
    "accent": "#39c5bb",
    "accent_on": "#000000",
    "accent_text": "#0f766e",
    "bubble_bg": "rgba(255,255,255,240)",
    "bubble_text": "#1d1d1f",
    "border": "#e5e5ea",
}
DARK_TOKENS = {
    "appearance": "dark",
    "resolved_mode": "dark",
    "accent": "#39c5bb",
    "accent_on": "#000000",
    "accent_text": "#5eead4",
    "bubble_bg": "rgba(35,35,38,246)",
    "bubble_text": "#f2f2f5",
    "border": "#3a3a41",
}
LIGHT_BG = "#f0ffffff"
DARK_BG = "#f6232326"
CLASSIC = {"background": "#fffaf0", "border": "#efc261", "foreground": "#403725"}


def _find_pet_root() -> str | None:
    for raw in PET_ROOT_CANDIDATES:
        if not raw:
            continue
        folder = os.path.abspath(raw)
        if os.path.isfile(os.path.join(folder, "pet", "__init__.py")):
            return folder
    return None


PET_ROOT = _find_pet_root()
if PET_ROOT:
    sys.path.insert(0, PET_ROOT)
    from pet import theme_tokens
    from pet.config import Config, normalize_pet_profile_snapshot
    from pet.settings_slot_config import SlotRoutedConfig
    from pet.speech_bubble import BUBBLE_STYLE_PRESETS, PetSpeechBubble


def _write(path: str, data) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False)


def _write_text(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def _tokens_path(folder: str) -> str:
    return os.path.join(folder, "theme_tokens.json")


def check_reader_fallback() -> list[str]:
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="pet-theme-") as folder:
        missing = _tokens_path(folder)
        theme_tokens.clear_cache()
        if theme_tokens.load_console_tokens(missing) is not None:
            failures.append("文件不存在时应返回 None")

        _write_text(missing, "{not json")
        if theme_tokens.load_console_tokens(missing, force=True) is not None:
            failures.append("坏 JSON 应返回 None")

        _write(missing, ["not", "an", "object"])
        if theme_tokens.load_console_tokens(missing, force=True) is not None:
            failures.append("顶层不是对象应返回 None")

        missing_border = dict(LIGHT_TOKENS)
        missing_border.pop("border")
        _write(missing, missing_border)
        if theme_tokens.load_console_tokens(missing, force=True) is not None:
            failures.append("缺 border 应返回 None（回退 classic_top）")

        bad_color = dict(LIGHT_TOKENS)
        bad_color["bubble_bg"] = "not-a-color"
        _write(missing, bad_color)
        if theme_tokens.load_console_tokens(missing, force=True) is not None:
            failures.append("非法 bubble_bg 应返回 None（回退 classic_top）")
    return failures


def check_reader_modes() -> list[str]:
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="pet-theme-") as folder:
        path = _tokens_path(folder)
        _write(path, LIGHT_TOKENS)
        theme_tokens.clear_cache()
        light = theme_tokens.load_console_tokens(path, force=True)
        if light is None:
            return ["合法 light 令牌读取失败"]
        if light.resolved_mode != "light":
            failures.append(f"light 模式读成 {light.resolved_mode!r}")
        if light.bubble_bg != LIGHT_BG:
            failures.append(f"light bubble_bg 应归一为 {LIGHT_BG}，实际 {light.bubble_bg!r}")
        if light.bubble_text != LIGHT_TOKENS["bubble_text"]:
            failures.append("light bubble_text 被改动")
        if light.border != LIGHT_TOKENS["border"]:
            failures.append("light border 被改动")
        if light.accent != LIGHT_TOKENS["accent"]:
            failures.append("light accent 被改动")

        _write(path, DARK_TOKENS)
        dark = theme_tokens.load_console_tokens(path, force=True)
        if dark is None or dark.resolved_mode != "dark":
            failures.append("dark 令牌读取失败或模式不对")
        elif dark.bubble_bg != DARK_BG:
            failures.append(f"dark bubble_bg 应归一为 {DARK_BG}，实际 {dark.bubble_bg!r}")

        resolved_wins = dict(LIGHT_TOKENS)
        resolved_wins["appearance"] = "system"
        resolved_wins["resolved_mode"] = "dark"
        _write(path, resolved_wins)
        tokens = theme_tokens.load_console_tokens(path, force=True)
        if tokens is None or tokens.resolved_mode != "dark":
            failures.append("resolved_mode=dark 应优先于 appearance=system")

        system_only = dict(LIGHT_TOKENS)
        system_only.pop("resolved_mode")
        system_only["appearance"] = "system"
        _write(path, system_only)
        tokens = theme_tokens.load_console_tokens(
            path, system_mode="dark", force=True)
        if tokens is None or tokens.resolved_mode != "dark":
            failures.append("system 缺少 resolved_mode 时应使用调用方给的系统模式")

        no_mode = dict(LIGHT_TOKENS)
        no_mode.pop("resolved_mode")
        no_mode.pop("appearance")
        _write(path, no_mode)
        tokens = theme_tokens.load_console_tokens(path, force=True)
        if tokens is None or tokens.resolved_mode != "light":
            failures.append("缺少模式字段时应按 bubble_bg 明暗推断")
    return failures


def check_reader_cache() -> list[str]:
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="pet-theme-") as folder:
        path = _tokens_path(folder)
        _write(path, LIGHT_TOKENS)
        theme_tokens.clear_cache()
        first = theme_tokens.load_console_tokens(path)
        second = theme_tokens.load_console_tokens(path)
        if first is None or second is not first:
            failures.append("同一 mtime/size 应命中缓存（不重复解析）")

        before = os.stat(path)
        _write(path, DARK_TOKENS)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000))
        third = theme_tokens.load_console_tokens(path)
        if third is None or third is first:
            failures.append("mtime 变化后应重新读取")
        elif third.resolved_mode != "dark":
            failures.append("重新读取后仍拿到 light 令牌")

        missing = os.path.join(folder, "never-written", "theme_tokens.json")
        if theme_tokens.load_console_tokens(missing) is not None:
            failures.append("不存在的文件读取应返回 None")
        os.makedirs(os.path.dirname(missing), exist_ok=True)
        _write(missing, LIGHT_TOKENS)
        created = theme_tokens.load_console_tokens(missing)
        if created is None:
            failures.append("文件稍后出现时应能读到（缺失结果不能永久缓存）")
    return failures


def _subprocess_tokens(folder: str, pet_root: str) -> tuple[int, str, str]:
    env = os.environ.copy()
    env.pop("DSH_PET_THEME_TOKENS", None)
    env.pop("PET_THEME_TOKENS", None)
    env["PYMSS_DATA_DIR"] = folder
    env["PYTHONIOENCODING"] = "utf-8"
    code = (
        "import json, sys\n"
        f"sys.path.insert(0, {pet_root!r})\n"
        "from pet.theme_tokens import load_console_tokens\n"
        "t = load_console_tokens()\n"
        "print(json.dumps(None if t is None else {\n"
        "    'resolved_mode': t.resolved_mode,\n"
        "    'bubble_bg': t.bubble_bg,\n"
        "    'bubble_text': t.bubble_text,\n"
        "    'border': t.border,\n"
        "}, ensure_ascii=False))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code],
        cwd=pet_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def check_cross_process() -> list[str]:
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="pet-theme-proc-") as folder:
        _write(_tokens_path(folder), DARK_TOKENS)
        code, out, err = _subprocess_tokens(folder, PET_ROOT or "")
        if code != 0:
            return [f"跨进程读取失败（{code}）：{err.strip()[-400:]}"]
        lines = [line for line in out.splitlines() if line.strip()]
        if not lines:
            return ["跨进程读取没有输出"]
        try:
            payload = json.loads(lines[-1])
        except json.JSONDecodeError as error:
            return [f"跨进程输出不是 JSON：{error}: {lines[-1][:200]}"]
        if payload is None:
            return ["子进程没有读到 PYMSS_DATA_DIR/theme_tokens.json"]
        expected = {
            "resolved_mode": "dark",
            "bubble_bg": DARK_BG,
            "bubble_text": DARK_TOKENS["bubble_text"],
            "border": DARK_TOKENS["border"],
        }
        for key, value in expected.items():
            if payload.get(key) != value:
                failures.append(f"跨进程 {key} 应为 {value!r}，实际 {payload.get(key)!r}")

        empty = os.path.join(folder, "empty")
        os.makedirs(empty, exist_ok=True)
        code, out, err = _subprocess_tokens(empty, PET_ROOT or "")
        if code != 0:
            failures.append(f"跨进程缺文件应正常返回（{code}）：{err.strip()[-300:]}")
        else:
            lines = [line for line in out.splitlines() if line.strip()]
            if not lines or lines[-1].strip() != "null":
                failures.append("跨进程缺文件应输出 null（调用方回退 classic_top）")
    return failures


def check_writer_compatibility() -> list[str]:
    """主项目 lib.theme 实际写出的 8 个字段必须能被桌宠读取器接受。"""
    failures: list[str] = []
    from lib import theme

    with tempfile.TemporaryDirectory(prefix="pet-theme-writer-") as folder:
        path = _tokens_path(folder)
        for mode in ("light", "dark"):
            payload = theme.write_tokens(
                path=path, mode=mode, accent="#39c5bb", appearance="system")
            tokens = theme_tokens.load_console_tokens(path, force=True)
            if tokens is None:
                failures.append(f"lib.theme 写出的 {mode} 令牌被桌宠拒绝")
                continue
            if tokens.resolved_mode != payload["resolved_mode"]:
                failures.append(f"{mode} resolved_mode 与主项目输出不一致")
            if tokens.bubble_text != payload["bubble_text"]:
                failures.append(f"{mode} bubble_text 与主项目输出不一致")
            if tokens.border != payload["border"]:
                failures.append(f"{mode} border 与主项目输出不一致")
            if tokens.accent != payload["accent"]:
                failures.append(f"{mode} accent 与主项目输出不一致")
    return failures


def check_console_preset() -> list[str]:
    failures: list[str] = []
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])  # noqa: F841 - 控件必须有 app
    with tempfile.TemporaryDirectory(prefix="pet-theme-bubble-") as folder:
        path = _tokens_path(folder)
        _write(path, LIGHT_TOKENS)
        old = os.environ.get("DSH_PET_THEME_TOKENS")
        os.environ["DSH_PET_THEME_TOKENS"] = path
        theme_tokens.clear_cache()
        bubble = PetSpeechBubble(style_id="console")
        try:
            if bubble.style_id != "console":
                failures.append(f"console 预设没选中，实际 {bubble.style_id!r}")
            if bubble._preset["background"] != LIGHT_BG:
                failures.append(
                    f"气泡背景应为 {LIGHT_BG}，实际 {bubble._preset['background']!r}")
            if bubble._preset["foreground"] != LIGHT_TOKENS["bubble_text"]:
                failures.append("气泡正文没有用 bubble_text")
            if bubble._preset["border"] != LIGHT_TOKENS["border"]:
                failures.append("气泡边框没有用 border")
            if LIGHT_TOKENS["bubble_text"] not in bubble.label.styleSheet():
                failures.append("正文 label 样式表没有用主题正文色")
            if bubble._theme_timer.isActive():
                failures.append("隐藏的气泡不应启动主题轮询定时器")

            plain = PetSpeechBubble(style_id="classic_top")
            try:
                if plain._preset is not BUBBLE_STYLE_PRESETS["classic_top"]:
                    failures.append("classic_top 预设被 console 令牌影响")
                if plain._theme_timer.isActive():
                    failures.append("classic_top 不应启动主题轮询定时器")
            finally:
                plain.deleteLater()

            _write(path, DARK_TOKENS)
            if not bubble._refresh_console_preset():
                failures.append("令牌改成 dark 后没有触发刷新")
            if bubble._preset["background"] != DARK_BG:
                failures.append(
                    f"dark 刷新后背景应为 {DARK_BG}，实际 {bubble._preset['background']!r}")
            if DARK_TOKENS["bubble_text"] not in bubble.label.styleSheet():
                failures.append("dark 刷新后正文 label 没用新正文色")

            os.remove(path)
            if not bubble._refresh_console_preset():
                failures.append("令牌文件删除后没有回退刷新")
            if bubble._preset["background"] != CLASSIC["background"]:
                failures.append("无令牌文件时应回退 classic_top 的背景")
            if bubble._preset["foreground"] != CLASSIC["foreground"]:
                failures.append("无令牌文件时应回退 classic_top 的正文色")
        finally:
            bubble.deleteLater()
            if old is None:
                os.environ.pop("DSH_PET_THEME_TOKENS", None)
            else:
                os.environ["DSH_PET_THEME_TOKENS"] = old
            theme_tokens.clear_cache()
    return failures


def check_existing_presets() -> list[str]:
    failures: list[str] = []
    expected = {
        "classic_top": ("#fffaf0", "#efc261", "#403725"),
        "paper_left": ("#ffffff", "#dce1e7", "#252a32"),
        "glass_right": ("#292d36", "#4d5360", "#f7f8fb"),
        "soft_blue_top": ("#eef6ff", "#a9c9ef", "#24466f"),
        "breath_bubble": ("#fbfeff", "#0e5968", "#23444d"),
    }
    for style_id, colors in expected.items():
        preset = BUBBLE_STYLE_PRESETS.get(style_id)
        if preset is None:
            failures.append(f"原有预设 {style_id} 丢了")
            continue
        actual = (preset["background"], preset["border"], preset["foreground"])
        if actual != colors:
            failures.append(f"原有预设 {style_id} 颜色被改动：{actual}")
    console = BUBBLE_STYLE_PRESETS.get("console")
    if console is None:
        failures.append("没有 console 预设")
    elif not console.get("theme_tokens"):
        failures.append("console 预设缺少按需读取令牌的标记")
    return failures


def check_console_style_roundtrip() -> list[str]:
    """console 必须能通过公开归一化 seam 和临时 SlotRoutedConfig 档案保存再加载。"""
    failures: list[str] = []
    normalized = normalize_pet_profile_snapshot({"self_talk_bubble_style": "console"})
    if normalized.get("self_talk_bubble_style") != "console":
        failures.append(
            "normalize_pet_profile_snapshot 把 console 归一回 "
            f"{normalized.get('self_talk_bubble_style')!r}"
        )
    with tempfile.TemporaryDirectory(prefix="pet-theme-config-") as folder:
        main = Config(base=folder, instance_id="")
        slot = Config(base=folder, instance_id="slot-0")
        config = SlotRoutedConfig(slot, main, 0)
        config.set("self_talk_bubble_style", "console")
        if config.get("self_talk_bubble_style") != "console":
            failures.append(
                "临时 SlotRoutedConfig.set 后 console 被归一回 "
                f"{config.get('self_talk_bubble_style')!r}"
            )
        if not config.save():
            failures.append(
                "临时 SlotRoutedConfig 保存失败（未触碰真实配置）："
                f"{config.last_save_failure}"
            )
        reloaded = SlotRoutedConfig(
            Config(base=folder, instance_id="slot-0"),
            Config(base=folder, instance_id=""),
            0,
        )
        if reloaded.get("self_talk_bubble_style") != "console":
            failures.append(
                "临时档案保存后重新加载 console 变成 "
                f"{reloaded.get('self_talk_bubble_style')!r}"
            )
    return failures


def check_quick_chat_console_theme() -> list[str]:
    """快速对话构造时取令牌、可见时轮询、隐藏/非 console 不轮询，且回退旧预设。"""
    failures: list[str] = []
    from pet.chat import session_store
    from pet.quick_chat import QuickChatBubble
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])  # noqa: F841 - 控件必须有 app
    old = os.environ.get("DSH_PET_THEME_TOKENS")
    with tempfile.TemporaryDirectory(prefix="pet-theme-quick-") as folder:
        path = _tokens_path(folder)
        _write(path, LIGHT_TOKENS)
        os.environ["DSH_PET_THEME_TOKENS"] = path
        theme_tokens.clear_cache()
        config = Config(base=folder, instance_id="")
        console = None
        plain = None
        try:
            config.data["self_talk_bubble_style"] = "console"
            console = QuickChatBubble(config)
            if getattr(console, "_style_id", None) != "console":
                failures.append(
                    f"快速对话没有选中 console 预设，实际 {getattr(console, '_style_id', None)!r}")
            if hasattr(console, "_refresh_console_preset"):
                if console._preset["background"] != LIGHT_BG:
                    failures.append(
                        f"快速对话构造时背景应为 {LIGHT_BG}，实际 "
                        f"{console._preset['background']!r}")
                if console._preset["foreground"] != LIGHT_TOKENS["bubble_text"]:
                    failures.append("快速对话构造时正文没有用 bubble_text")
                if console._preset["border"] != LIGHT_TOKENS["border"]:
                    failures.append("快速对话构造时边框没有用 border")
                sheet = console.styleSheet()
                for label, value in (
                    ("背景", LIGHT_BG),
                    ("正文", LIGHT_TOKENS["bubble_text"]),
                    ("边框", LIGHT_TOKENS["border"]),
                ):
                    if value not in sheet:
                        failures.append(f"快速对话构造时样式表没有用主题{label} {value}")
            else:
                failures.append("QuickChatBubble 没有主题刷新入口 _refresh_console_preset")

            timer = getattr(console, "_theme_timer", None)
            if timer is None:
                failures.append("QuickChatBubble 没有主题轮询定时器")
            else:
                if timer.interval() != 1000:
                    failures.append(f"主题轮询间隔应为 1000ms，实际 {timer.interval()}")
                if timer.isActive():
                    failures.append("隐藏的快速对话不应启动主题轮询")

            _write(path, DARK_TOKENS)
            if hasattr(console, "_refresh_console_preset"):
                if not console._refresh_console_preset():
                    failures.append("令牌改成 dark 后快速对话没有触发刷新")
                if console._preset["background"] != DARK_BG:
                    failures.append(
                        f"dark 刷新后快速对话背景应为 {DARK_BG}，实际 "
                        f"{console._preset['background']!r}")
                sheet = console.styleSheet()
                for label, value in (
                    ("背景", DARK_BG),
                    ("正文", DARK_TOKENS["bubble_text"]),
                    ("边框", DARK_TOKENS["border"]),
                ):
                    if value not in sheet:
                        failures.append(f"dark 刷新后样式表没有用新{label} {value}")

            if hasattr(console, "_poll_console_theme"):
                console.show()
                if not console.isVisible():
                    failures.append("离屏平台下快速对话 show() 后不可见")
                if timer is not None and not timer.isActive():
                    failures.append("可见的 console 快速对话应启动主题轮询")
                _write(path, LIGHT_TOKENS)
                if timer is not None:
                    timer.timeout.emit()
                    if console._preset["background"] != LIGHT_BG:
                        failures.append("可见轮询触发后快速对话没有换回 light 主题")
                else:
                    failures.append("缺少主题轮询定时器，无法验证可见轮询")
                console.hide()
                if timer is not None and timer.isActive():
                    failures.append("隐藏后快速对话应停止主题轮询")
            else:
                failures.append("QuickChatBubble 没有轮询入口 _poll_console_theme")

            if hasattr(console, "_refresh_console_preset"):
                os.remove(path)
                if not console._refresh_console_preset():
                    failures.append("令牌文件删除后快速对话没有回退刷新")
                if console._preset["background"] != CLASSIC["background"]:
                    failures.append("无令牌文件时快速对话应回退 classic_top 背景")
                if console._preset["foreground"] != CLASSIC["foreground"]:
                    failures.append("无令牌文件时快速对话应回退 classic_top 正文色")
                if console._preset["border"] != CLASSIC["border"]:
                    failures.append("无令牌文件时快速对话应回退 classic_top 边框")

            config.data["self_talk_bubble_style"] = "classic_top"
            plain = QuickChatBubble(config)
            if plain._preset is not BUBBLE_STYLE_PRESETS["classic_top"]:
                failures.append("classic_top 快速对话被 console 令牌影响")
            plain_timer = getattr(plain, "_theme_timer", None)
            if plain_timer is not None and plain_timer.isActive():
                failures.append("classic_top 快速对话不应启动主题轮询")
            plain.show()
            if plain_timer is not None and plain_timer.isActive():
                failures.append("可见的 classic_top 快速对话也不应启动主题轮询")
            plain.hide()
        finally:
            for widget in (console, plain):
                if widget is not None:
                    try:
                        widget.hide()
                        widget.deleteLater()
                    except RuntimeError:
                        pass  # 控件已在销毁中
            session_store.close_writer_for_root(
                os.path.join(config.dir, "sessions"), timeout=10.0)
            if old is None:
                os.environ.pop("DSH_PET_THEME_TOKENS", None)
            else:
                os.environ["DSH_PET_THEME_TOKENS"] = old
            theme_tokens.clear_cache()
    return failures


def main() -> int:
    if PET_ROOT is None:
        print("跳过：没找到 dsh-pet 目录（桌宠未随包/未同步）")
        return 0
    failures: list[str] = []
    checks = (
        check_reader_fallback,
        check_reader_modes,
        check_reader_cache,
        check_cross_process,
        check_writer_compatibility,
        check_console_preset,
        check_existing_presets,
        check_console_style_roundtrip,
        check_quick_chat_console_theme,
    )
    for check in checks:
        try:
            found = check()
        except Exception as error:  # noqa: BLE001 - 测试自身要报出具体哪一项崩了
            found = [f"{check.__name__} 抛异常：{type(error).__name__}: {error}"]
        failures.extend(found)
    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("桌宠气泡主题测试通过：跨进程令牌读取、light/dark/system、缓存与 classic_top 回退")
    return 0


if __name__ == "__main__":
    sys.exit(main())
