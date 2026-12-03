"""M7 主题令牌测试：三态外观、语义色板、对比度、派生键不落盘、缓存/原子保存与悬浮窗跟随。

只读写临时目录，不碰真实 data/theme.json、不改系统主题、不起真实窗口。
运行：python -X utf8 tests/test_theme_tokens.py
"""
from __future__ import annotations

import ast
import contextlib
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import float_style, theme

REQUIRED_ROLES = (
    "window", "card", "text", "muted", "border",
    "button", "input", "input_border", "popup",
    "disabled", "shadow", "float", "float_bg", "bubble", "bubble_bg",
    "bubble_text", "accent", "accent_text", "accent_on", "accent_hover",
    "accent_tint", "danger", "warning",
)
TOKEN_KEYS = {
    "appearance", "resolved_mode", "accent", "accent_on", "accent_text",
    "bubble_bg", "bubble_text", "border",
}
# palette() 由基础色/强调色算出来的别名；只能运行期存在，不能写回 theme.json。
DERIVED_PALETTE_KEYS = {
    "tooltip", "tooltip_text", "tooltip_border",
    "menu", "menu_text", "menu_border", "menu_hover", "menu_hover_text",
    "list_selected", "list_selected_text",
    "nav_text", "nav_selected_text",
    "scroll", "scroll_hover",
}


def _write_json(path: str, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False)


def _read_json(path: str) -> dict:
    with open(path, encoding="utf-8-sig") as handle:
        return json.load(handle)


def _tmpdir():
    return tempfile.TemporaryDirectory(prefix="theme-tokens-")


@contextlib.contextmanager
def _active_theme(theme_path: str, token_path: str):
    old_file, old_tokens = theme.FILE, theme.TOKENS_FILE
    theme.FILE, theme.TOKENS_FILE = str(theme_path), str(token_path)
    theme.invalidate()
    try:
        yield
    finally:
        theme.FILE, theme.TOKENS_FILE = old_file, old_tokens
        theme.invalidate()


@contextlib.contextmanager
def _system_dark(value: bool | None):
    old = theme.read_system_dark
    if value is not None:
        theme.read_system_dark = lambda: bool(value)
    try:
        yield
    finally:
        theme.read_system_dark = old


def _rgba_hex(value) -> str:
    return "#{:02x}{:02x}{:02x}".format(*value[:3])


def check_appearance_modes() -> list[str]:
    failures = []
    with _tmpdir() as folder:
        path = os.path.join(folder, "theme.json")
        token = os.path.join(folder, "theme_tokens.json")
        _write_json(path, {"accent": "#39c5bb", "appearance": "light"})
        with _active_theme(path, token):
            if theme.appearance() != "light":
                failures.append(f"appearance light 读成 {theme.appearance()!r}")
            if theme.resolved_mode() != "light":
                failures.append("light 模式 resolved_mode 应为 light")
            theme.update({"appearance": "dark"})
            if theme.appearance() != "dark" or theme.resolved_mode() != "dark":
                failures.append("dark 模式没有生效")
            with _system_dark(True):
                if theme.resolved_mode("system") != "dark":
                    failures.append("system + 系统暗色 应解析成 dark")
            with _system_dark(False):
                if theme.resolved_mode("system") != "light":
                    failures.append("system + 系统亮色 应解析成 light")
            if theme.resolved_mode("bogus") not in ("light", "dark"):
                failures.append("非法 appearance 没有安全回退到 light/dark")
            if theme.resolved_mode("system", system_dark=True) != "dark":
                failures.append("显式 system_dark=True 没有解析成 dark")
    return failures


def check_migration_and_invalid_values() -> list[str]:
    failures = []
    with _tmpdir() as folder:
        path = os.path.join(folder, "theme.json")
        token = os.path.join(folder, "theme_tokens.json")
        # 旧版 theme.json：没有 appearance / 语义令牌，未知键必须保留
        _write_json(path, {
            "accent": "#6ec6f0",
            "bg_image": "D:/pictures/a.png",
            "cover_mode": "vinyl",
            "chat_font": 20,
            "unknown": {"keep": True},
        })
        with _active_theme(path, token), _system_dark(True):
            values = theme.values()
            if values.get("appearance") != theme.DEFAULT_APPEARANCE:
                failures.append(
                    f"旧文件迁移后的 appearance 应为 {theme.DEFAULT_APPEARANCE}，"
                    f"实际 {values.get('appearance')!r}")
            if values.get("resolved_mode") != theme.resolve(theme.DEFAULT_APPEARANCE, True):
                failures.append("旧文件迁移后的 resolved_mode 与默认外观不一致")
            if values.get("accent") != "#6ec6f0":
                failures.append("旧文件 accent 被改动")
            if values.get("unknown") != {"keep": True}:
                failures.append("values() 丢了未知键")
            if "window" not in values or "accent_text" not in values:
                failures.append("values() 没有带出完整语义令牌")
            if len(theme.COLORS) != 12:
                failures.append(f"COLORS 应为 12 档色板，实际 {len(theme.COLORS)}")
            if values.get("bg_image") != "D:/pictures/a.png":
                failures.append("values() 丢了背景图")
            if values.get("chat_font") != 20:
                failures.append("values() 丢了对话字号")

            theme.update({
                "appearance": "neon",
                "accent": "not-a-color",
                "chat_font": "abc",
                "card_alpha": 999,
                "cover_mode": "weird",
                "later": "kept",
            })
            values = theme.values()
            if values["appearance"] != theme.DEFAULT_APPEARANCE:
                failures.append(
                    f"非法 appearance 应回退 {theme.DEFAULT_APPEARANCE}，实际 {values['appearance']!r}")
            if values["accent"] != theme.DEFAULT_ACCENT:
                failures.append(f"非法 accent 应回退 {theme.DEFAULT_ACCENT}")
            if values["chat_font"] != theme.DEFAULT_CHAT_FONT:
                failures.append("非法 chat_font 应回退默认值")
            if values["card_alpha"] != 255:
                failures.append("card_alpha 超范围应夹到 255")
            if values["cover_mode"] != "square":
                failures.append("非法 cover_mode 应回退 square")
            if values.get("unknown") != {"keep": True} or values.get("later") != "kept":
                failures.append("update 没有保留未知键")

            theme.update({"card_alpha": 0, "accent": "#a78bfa"})
            if theme.values()["card_alpha"] != 0:
                failures.append("合法值 card_alpha=0 被吞掉")

        raw = _read_json(path)
        if raw.get("appearance") != theme.DEFAULT_APPEARANCE or raw.get("accent") != "#a78bfa":
            failures.append("update 落盘内容不是清洗后的值")
        if raw.get("unknown") != {"keep": True}:
            failures.append("update 落盘丢了未知键")
    return failures


def check_cache_mtime_and_size() -> list[str]:
    failures = []
    with _tmpdir() as folder:
        path = os.path.join(folder, "theme.json")
        token = os.path.join(folder, "theme_tokens.json")
        _write_json(path, {"accent": "#111111"})
        before = os.stat(path)
        with _active_theme(path, token):
            if theme.values(path)["accent"] != "#111111":
                failures.append("首次读取 accent 不对")
            # 同长度内容，只改 mtime_ns：必须靠 mtime_ns 失效缓存
            _write_json(path, {"accent": "#222222"})
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000))
            after = os.stat(path)
            if after.st_mtime_ns == before.st_mtime_ns:
                failures.append("测试环境没改掉 mtime_ns，无法验证 mtime_ns 缓存")
            elif theme.values(path)["accent"] != "#222222":
                failures.append("mtime_ns 变了但缓存没有失效")
            # 长度变化 + 还原 mtime_ns：必须靠 size 失效缓存
            keep = os.stat(path)
            _write_json(path, {"accent": "#222222", "extra": 1})
            os.utime(path, ns=(keep.st_atime_ns, keep.st_mtime_ns))
            if os.stat(path).st_size == keep.st_size:
                failures.append("测试文件没有变大，无法验证 size 缓存")
            if theme.values(path).get("extra") != 1:
                failures.append("文件大小变了但缓存没有失效")
    return failures


def check_atomic_save() -> list[str]:
    failures = []
    with _tmpdir() as folder:
        path = os.path.join(folder, "theme.json")
        token = os.path.join(folder, "theme_tokens.json")
        _write_json(path, {"accent": "#39c5bb", "keep": 1})
        with _active_theme(path, token):
            theme.update({"appearance": "dark"})
        leftovers = [name for name in os.listdir(folder) if name.endswith(".tmp")]
        if leftovers:
            failures.append(f"原子写留下临时文件：{leftovers}")
        try:
            raw = _read_json(path)
        except Exception as error:  # noqa: BLE001
            failures.append(f"落盘 JSON 坏了：{error}")
            raw = {}
        if raw.get("keep") != 1 or raw.get("appearance") != "dark":
            failures.append(f"原子写内容不对：{raw}")
    return failures


def check_palette_roles() -> list[str]:
    failures = []
    for mode in ("light", "dark"):
        palette = theme.palette(mode, "#39c5bb")
        for key in REQUIRED_ROLES:
            if key not in palette:
                failures.append(f"{mode} 色板缺 {key}")
                continue
            value = palette[key]
            if key in ("float", "bubble") and isinstance(value, dict):
                for sub in ("bg", "text", "border"):
                    if not theme.is_color(value.get(sub)):
                        failures.append(f"{mode} 色板 {key}.{sub} 不是合法颜色：{value.get(sub)!r}")
            elif not theme.is_color(value):
                failures.append(f"{mode} 色板 {key} 不是合法颜色：{value!r}")
        if failures:
            continue
        if not theme.is_color(palette["float_bg"]) or not theme.is_color(palette["bubble_bg"]):
            failures.append(f"{mode} float_bg/bubble_bg 不是合法颜色")
        for key in ("text", "muted", "disabled"):
            for background in ("window", "card"):
                ratio = theme.contrast_ratio(palette[key], palette[background])
                if ratio < 4.5:
                    failures.append(
                        f"{mode} {key} 对 {background} 对比度 {ratio:.2f} < 4.5")
        ratio = theme.contrast_ratio(palette["input_border"], palette["input"])
        if ratio < 4.5:
            failures.append(f"{mode} input_border 对 input 对比度 {ratio:.2f} < 4.5")
        ratio = theme.contrast_ratio(palette["bubble_text"], palette["bubble_bg"])
        if ratio < 4.5:
            failures.append(f"{mode} bubble_text 对 bubble_bg 对比度 {ratio:.2f} < 4.5")
        for key in ("danger", "warning"):
            ratio = theme.contrast_ratio(palette[key], palette["card"])
            if ratio < 4.5:
                failures.append(f"{mode} {key} 对 card 对比度 {ratio:.2f} < 4.5")
        ratio = theme.contrast_ratio(palette["text"], palette["accent_tint"])
        if ratio < 4.5:
            failures.append(f"{mode} 正文在 accent_tint 上对比度 {ratio:.2f} < 4.5")
        if palette["text"].lower() == palette["accent"].lower():
            failures.append(f"{mode} 把 accent 当正文色用了")
        if palette["accent_on"] not in ("#000000", "#ffffff"):
            failures.append(f"{mode} accent_on 应为黑/白自动选，实际 {palette['accent_on']}")
        ratio = theme.contrast_ratio(palette["accent_on"], palette["accent"])
        if ratio < 4.5:
            failures.append(f"{mode} accent_on 对 accent 对比度 {ratio:.2f} < 4.5")
        ratio = theme.contrast_ratio(palette["accent_on"], palette["accent_hover"])
        if ratio < 4.5:
            failures.append(f"{mode} accent_on 对 accent_hover 对比度 {ratio:.2f} < 4.5")
    light, dark = theme.palette("light", "#39c5bb"), theme.palette("dark", "#39c5bb")
    if light["window"] == dark["window"] or light["text"] == dark["text"]:
        failures.append("light/dark 色板没有区分")
    invalid = theme.palette("light", "not-a-color")
    if invalid["accent"] != theme.DEFAULT_ACCENT:
        failures.append("palette 非法 accent 没回退默认色")
    if theme.palette("light", "#abc")["accent"] != "#aabbcc":
        failures.append("#abc 没有规范成 #aabbcc")
    return failures


def check_all_accent_contrast() -> list[str]:
    failures = []
    accents = list(theme.ACCENT_COLORS.values())
    if len(accents) != 12:
        failures.append(f"应覆盖 12 个色板，实际 {len(accents)}")
    for mode in ("light", "dark"):
        for accent in accents:
            palette = theme.palette(mode, accent)
            for background in ("window", "card"):
                ratio = theme.contrast_ratio(palette["accent_text"], palette[background])
                if ratio < 4.5:
                    failures.append(
                        f"{mode} {accent} accent_text 对 {background} {ratio:.2f} < 4.5")
            ratio = theme.contrast_ratio(palette["accent_on"], palette["accent"])
            if ratio < 4.5:
                failures.append(f"{mode} {accent} accent_on 对填充 {ratio:.2f} < 4.5")
            ratio = theme.contrast_ratio(palette["text"], palette["accent_tint"])
            if ratio < 4.5:
                failures.append(f"{mode} {accent} 正文对 accent_tint {ratio:.2f} < 4.5")
    return failures


def check_color_helpers() -> list[str]:
    failures = []
    for value in ("#39c5bb", "#ABC", "#39c5bbff", "rgb(57, 197, 187)",
                  "rgba(57,197,187,0.8)"):
        if not theme.is_color(value):
            failures.append(f"合法颜色被拒绝：{value!r}")
    for value in ("", "red", "#12345", "#gggggg", "rgb(300,0,0)", None):
        if theme.is_color(value):
            failures.append(f"非法颜色被接受：{value!r}")
    if theme.contrast_ratio("#000000", "#ffffff") < 20.9:
        failures.append("黑白对比度不是 21:1")
    if theme.relative_luminance("#ffffff") != 1.0:
        failures.append("白色相对亮度不是 1.0")
    return failures


def check_signature_and_qss() -> list[str]:
    failures = []
    with _tmpdir() as folder:
        path = os.path.join(folder, "theme.json")
        token = os.path.join(folder, "theme_tokens.json")
        _write_json(path, {"appearance": "light", "accent": "#39c5bb"})
        with _active_theme(path, token):
            first = theme.signature()
            if not isinstance(first, (str, tuple, list)) or not first:
                failures.append("signature 应返回非空指纹")
            template = (
                "QWidget{color:{text};background:{card};border:1px solid {border};}"
                "QPushButton{background:{accent};color:{accent_on};}"
                "QLabel{color:%ACCENT_TEXT%;}"
                "QToolTip{color:$accent_tint;}"
            )
            qss = theme.qss(template)
            for placeholder in ("{text}", "{card}", "{border}", "{accent}",
                                "{accent_on}", "%ACCENT_TEXT%", "$accent_tint"):
                if placeholder in qss:
                    failures.append(f"qss 占位符 {placeholder} 没有替换")
                    break
            if "$accent_tint" in template:
                if theme.palette("light", "#39c5bb")["accent_tint"] not in qss:
                    failures.append("qss 没有替换 $accent_tint")
            else:
                failures.append("qss 测试模板没有覆盖 $accent_tint")
            palette = theme.palette("light", "#39c5bb")
            if palette["text"] not in qss or palette["accent_on"] not in qss:
                failures.append("qss 没有使用语义令牌")
            if theme.qss_replace is not theme.qss:
                failures.append("qss_replace 应与 qss 是同一入口")
            theme.update({"accent": "#a78bfa"})
            if theme.signature() == first:
                failures.append("accent 变化后 signature 没变")
            if theme.accent_text() != theme.palette("light", "#a78bfa")["accent_text"]:
                failures.append("顶层 accent_text 没跟当前主题")
            if theme.accent_on() not in ("#000000", "#ffffff"):
                failures.append("顶层 accent_on 不是黑白")
    return failures


def check_token_file() -> list[str]:
    failures = []
    with _tmpdir() as folder:
        path = os.path.join(folder, "theme.json")
        token = os.path.join(folder, "theme_tokens.json")
        with _active_theme(path, token):
            payload = theme.write_tokens(
                path=token, mode="dark", accent="#39c5bb", appearance="system")
            if set(payload) != TOKEN_KEYS:
                failures.append(f"令牌文件键不对：{sorted(payload)}")
            if payload.get("resolved_mode") != "dark" or payload.get("appearance") != "system":
                failures.append("令牌文件 appearance/resolved_mode 不对")
            palette = theme.palette("dark", "#39c5bb")
            for key, source in (("accent", "accent"), ("accent_on", "accent_on"),
                                ("accent_text", "accent_text"),
                                ("bubble_bg", "bubble_bg"), ("bubble_text", "bubble_text"),
                                ("border", "border")):
                if payload.get(key) != palette[source]:
                    failures.append(f"令牌文件 {key} 与色板 {source} 不一致")
            raw = _read_json(token)
            if set(raw) != TOKEN_KEYS:
                failures.append("落盘令牌文件多了/少了键")
            for secret in ("font", "bg_image", "chat_font", "unknown"):
                if secret in raw:
                    failures.append(f"令牌文件泄漏了配置键 {secret}")
    return failures


def check_token_file_on_update() -> list[str]:
    failures = []
    with _tmpdir() as folder:
        path = os.path.join(folder, "theme.json")
        token = os.path.join(folder, "theme_tokens.json")
        _write_json(path, {"accent": "#6ec6f0", "secret": "keep-out"})
        with _active_theme(path, token):
            theme.update({"appearance": "dark"})
            if not os.path.isfile(token):
                failures.append("update 后没有生成 data/theme_tokens.json")
                return failures
            raw = _read_json(token)
            if set(raw) != TOKEN_KEYS:
                failures.append(f"update 生成的令牌键不对：{sorted(raw)}")
            if raw.get("appearance") != "dark" or raw.get("resolved_mode") != "dark":
                failures.append("update 生成令牌的 appearance/resolved_mode 不对")
            if "secret" in raw:
                failures.append("update 生成的令牌泄漏了未知配置")
    return failures


def check_system_dark() -> list[str]:
    failures = []
    value = theme.read_system_dark()
    if not isinstance(value, bool):
        failures.append(f"read_system_dark 应返回 bool，实际 {type(value).__name__}")
    with _tmpdir() as folder:
        path = os.path.join(folder, "theme.json")
        token = os.path.join(folder, "theme_tokens.json")
        _write_json(path, {"appearance": "system", "accent": "#39c5bb"})
        with _active_theme(path, token), _system_dark(True):
            if theme.values()["resolved_mode"] != "dark":
                failures.append("system 外观没读实际系统（暗）")
        with _active_theme(path, token), _system_dark(False):
            if theme.values()["resolved_mode"] != "light":
                failures.append("system 外观没读实际系统（亮）")
    return failures


def check_float_style_modes() -> list[str]:
    failures = []
    light = float_style.palette("card", "light")
    dark = float_style.palette("card", "dark")
    if light == dark:
        failures.append("卡片色板没有跟随 light/dark")
    if float_style.is_dark("card", "light"):
        failures.append("light 卡片被当成暗色")
    if not float_style.is_dark("card", "dark"):
        failures.append("dark 卡片没被当成暗色")
    if theme.contrast_ratio(_rgba_hex(light["fg"]), _rgba_hex(light["card_bg"])) < 4.5:
        failures.append("light 卡片正文对比度不足")
    if theme.contrast_ratio(_rgba_hex(dark["fg"]), _rgba_hex(dark["card_bg"])) < 4.5:
        failures.append("dark 卡片正文对比度不足")
    fixed = {mode: float_style.palette(mode, "light") for mode in ("ghost", "green", "black")}
    for mode, palette in fixed.items():
        if palette != float_style.palette(mode, "dark"):
            failures.append(f"{mode} 不应跟随主题变化")
        if palette["fg"] != (255, 255, 255):
            failures.append(f"{mode} 应保持白字高对比")
        if not float_style.is_dark(mode, "light"):
            failures.append(f"{mode} 应始终按暗底处理")
    if fixed["green"]["card_bg"] != (0, 177, 64, 255):
        failures.append("绿幕底色被改了")
    if fixed["black"]["card_bg"] != (0, 0, 0, 255):
        failures.append("黑幕底色被改了")
    if fixed["ghost"]["card_bg"][3] != 70:
        failures.append("透明模式暗纱被改了")
    if float_style.palette("bogus", "light") != light:
        failures.append("非法背景模式应回退 card")
    with _tmpdir() as folder:
        path = os.path.join(folder, "theme.json")
        token = os.path.join(folder, "theme_tokens.json")
        _write_json(path, {"appearance": "dark", "accent": "#39c5bb"})
        with _active_theme(path, token):
            if float_style.palette("card") != float_style.palette("card", "dark"):
                failures.append("卡片模式没有跟随当前解析出的暗色主题")
            if not float_style.is_dark("card"):
                failures.append("卡片模式没有跟随当前解析出的暗色主题（is_dark）")
    return failures


def check_float_style_opacity_and_files() -> list[str]:
    failures = []
    with _tmpdir() as folder:
        path = os.path.join(folder, "float_style.json")
        _write_json(path, {"background": "card", "font_size": 20, "opacity": 55,
                           "bg_image": "D:/pictures/bg.png", "unknown": 1})
        if float_style.read_opacity(path) != 55:
            failures.append("opacity=55 读不出来")
        float_style.write_opacity(0, path)
        if float_style.read_opacity(path) != 0:
            failures.append("opacity=0 被 or 兜底吞掉")
        if float_style.card_bg_rgba("card", "light", path)[3] != 0:
            failures.append("opacity=0 时卡片 alpha 不是 0")
        float_style.write_opacity(50, path)
        if float_style.read_opacity(path) != 50:
            failures.append("写 opacity 后缓存没有失效")
        if float_style.card_bg_rgba("card", "light", path)[3] != 128:
            failures.append("opacity=50 的 alpha 不是 128")
        float_style.write_font(22, path)
        if float_style.read_font(path) != 22:
            failures.append("字体字号写入后读不回来")
        float_style.write_bg_image("D:/pictures/new.png", path)
        if float_style.read_bg_image(path) != "D:/pictures/new.png":
            failures.append("背景图写入后读不回来")
        float_style.write("ghost", path)
        raw = _read_json(path)
        if (raw.get("font_size") != 22 or raw.get("opacity") != 50
                or raw.get("bg_image") != "D:/pictures/new.png"
                or raw.get("unknown") != 1):
            failures.append(f"写背景模式时丢了其它键：{raw}")
        if raw.get("background") != "ghost":
            failures.append("背景模式没写进去")
        leftovers = [name for name in os.listdir(folder) if name.endswith(".tmp")]
        if leftovers:
            failures.append(f"悬浮窗配置留下临时文件：{leftovers}")
    return failures


def _call_target(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return f"{func.value.id}.{func.attr}"
    if isinstance(func, ast.Name):
        return func.id
    return ""


def check_derived_palette_keys_not_persisted() -> list[str]:
    """palette() 的 14 个别名只能由色板生成，真实保存路径不能把它们写回文件。

    模拟 `_watch_theme_file -> apply_theme -> save_theme`：把 values()（含全部运行期
    令牌）交给 update()。派生键必须被拒绝，未知用户键必须保留，运行期仍能取到色。
    """
    failures: list[str] = []
    with _tmpdir() as folder:
        path = os.path.join(folder, "theme.json")
        token = os.path.join(folder, "theme_tokens.json")
        _write_json(path, {
            "appearance": "dark",
            "accent": "#39c5bb",
            "personal_note": "别丢",
            "legacy_user_key": {"keep": 1},
            # 旧版本污染过的派生键：保存时应清掉，不能继续落盘。
            **{key: "#123456" for key in DERIVED_PALETTE_KEYS},
        })
        with _active_theme(path, token):
            missing = DERIVED_PALETTE_KEYS - theme._derived_keys()
            if missing:
                failures.append(f"派生色键没有登记到 _derived_keys：{sorted(missing)}")
            remaining = (set(theme.palette("light", "#39c5bb"))
                         - theme._derived_keys() - {"accent"})
            if remaining:
                failures.append(f"palette() 仍有未登记的派生键：{sorted(remaining)}")

            runtime = theme.values()
            absent = DERIVED_PALETTE_KEYS - set(runtime)
            if absent:
                failures.append(f"运行期 values() 缺少派生色：{sorted(absent)}")

            theme.update(runtime)
            raw = _read_json(path)
            leaked = sorted(DERIVED_PALETTE_KEYS & set(raw))
            if leaked:
                failures.append(f"派生色被写回 theme.json：{leaked}")
            if raw.get("personal_note") != "别丢":
                failures.append("update 丢了未知用户键 personal_note")
            if raw.get("legacy_user_key") != {"keep": 1}:
                failures.append("update 丢了未知用户键 legacy_user_key")
            if raw.get("accent") != "#39c5bb" or raw.get("appearance") != "dark":
                failures.append("update 没有保留用户选择的 accent/appearance")

            after = theme.values()
            for key in DERIVED_PALETTE_KEYS:
                if after.get(key) != runtime.get(key):
                    failures.append(f"落盘后运行期派生色 {key} 没有继续由色板生成")
                    break
    return failures


def check_startup_token_export() -> list[str]:
    """main() 必须先写八字段主题令牌再建 Console；写失败不能挡界面。

    不执行 main()（那会起真窗口），只看语法树：
    调用必须是 theme.write_tokens() 本体、无测试路径参数、位于 Console() 之前，
    并且包在 try/except 里；再用临时目录跑一次无参导出，确认落盘就是八字段。
    """
    failures: list[str] = []
    console_file = os.path.join(ROOT, "控制台.py")
    with open(console_file, encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), filename=console_file)
    main_fn = next((node for node in tree.body
                    if isinstance(node, ast.FunctionDef) and node.name == "main"), None)
    if main_fn is None:
        return ["控制台.py 找不到 main()"]

    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(main_fn):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    writes: list[ast.Call] = []
    consoles: list[ast.Call] = []
    for node in ast.walk(main_fn):
        if not isinstance(node, ast.Call):
            continue
        target = _call_target(node)
        if target == "theme.write_tokens":
            writes.append(node)
        elif target == "Console":
            consoles.append(node)

    if len(writes) != 1:
        failures.append(
            f"main() 应在启动时显式调用一次 theme.write_tokens()，实际 {len(writes)} 次")
    if not consoles:
        failures.append("main() 里找不到 Console() 构造")
    elif writes and writes[0].lineno >= min(node.lineno for node in consoles):
        failures.append("theme.write_tokens() 必须在 window = Console() 之前调用")

    if writes:
        call = writes[0]
        if call.args or call.keywords:
            failures.append("启动导出必须写生产令牌文件，不能给 theme.write_tokens() 传测试路径")
        # 内层函数里的调用不算启动路径
        parent = parents.get(call)
        nested = False
        while parent is not None and parent is not main_fn:
            if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                nested = True
                break
            parent = parents.get(parent)
        if nested:
            failures.append("theme.write_tokens() 要写在 main() 启动路径上，不能藏在内部函数里")
        parent = parents.get(call)
        guarded = False
        try_node = None
        while parent is not None:
            if isinstance(parent, ast.Try):
                guarded = True
                try_node = parent
                break
            parent = parents.get(parent)
        if not guarded:
            failures.append("theme.write_tokens() 要包在 try/except 里，写失败不能挡界面")
        elif try_node is not None:
            records_error = any(
                isinstance(child, ast.Call)
                and _call_target(child) in ("log.warning", "log.error", "print")
                for handler in try_node.handlers
                for child in ast.walk(handler)
            )
            if not records_error:
                failures.append("主题令牌导出失败要记录一行精简错误，不能静默吞掉")

    # 启动调用没有参数，实际落盘路径就是 theme.TOKENS_FILE；用临时目录走一遍同形态调用。
    with _tmpdir() as folder:
        path = os.path.join(folder, "theme.json")
        token = os.path.join(folder, "theme_tokens.json")
        _write_json(path, {"appearance": "dark", "accent": "#39c5bb"})
        with _active_theme(path, token):
            payload = theme.write_tokens()
            if set(payload) != TOKEN_KEYS:
                failures.append(f"启动无参导出的字段不对：{sorted(payload)}")
            if payload.get("appearance") != "dark" or payload.get("resolved_mode") != "dark":
                failures.append("启动无参导出没有按当前 theme.json 解析 appearance")
            raw = _read_json(token)
            if set(raw) != TOKEN_KEYS:
                failures.append(f"启动无参落盘的字段不对：{sorted(raw)}")
    return failures


def main() -> int:
    failures: list[str] = []
    checks = (
        check_appearance_modes,
        check_migration_and_invalid_values,
        check_cache_mtime_and_size,
        check_atomic_save,
        check_palette_roles,
        check_all_accent_contrast,
        check_color_helpers,
        check_signature_and_qss,
        check_token_file,
        check_token_file_on_update,
        check_derived_palette_keys_not_persisted,
        check_startup_token_export,
        check_system_dark,
        check_float_style_modes,
        check_float_style_opacity_and_files,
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
    print("主题令牌测试通过：三态外观、12 色板对比度、缓存/原子保存、派生键不落盘、启动导出、令牌文件与悬浮窗跟随")
    return 0


if __name__ == "__main__":
    sys.exit(main())
