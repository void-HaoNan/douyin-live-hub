"""主题取值的唯一入口：控制台、悬浮窗、桌宠气泡都从这里拿。

以前控制台和悬浮窗各读一遍 data/theme.json、各写一份默认值，
改主题色之后总有一边没跟上。现在只在这里读文件，别处一律调函数。

2026-11-17（M7）新增：
- appearance = light / dark / system；system 运行时解析成实际模式；
- palette() 只返回语义令牌（窗口、卡片、正文、边框、输入框、弹层、禁用、阴影…），
  界面里不再写死颜色；
- update() 合并写入，未知键和 appearance 原样保留；
- signature() 覆盖模式 / 字体 / 背景，供窗口轮询“有没有变”；
- accent_on() / accent_text() 负责强调色上面的文字和强调色文字的对比度；
- write_tokens() 只导出外部桌宠需要的 8 个字段，绝不带出其它配置。
"""
from __future__ import annotations

import json
import math
import os
import tempfile
import threading

from lib import apppaths

HERE = apppaths.app_dir()
FILE = os.path.join(HERE, "data", "theme.json")
TOKENS_FILE = os.path.join(HERE, "data", "theme_tokens.json")

APPEARANCES = ("light", "dark", "system")
DEFAULT_APPEARANCE = "light"

# 主题窗口里的 12 档强调色（保留 2026-11-08 定下的色板）
ACCENT_COLORS = {
    "初音绿": "#39c5bb",
    "天蓝": "#6ec6f0",
    "经典蓝": "#4a90e2",
    "薄荷绿": "#4ecdc4",
    "樱花粉": "#ff9eb5",
    "玫瑰红": "#ff6b81",
    "暖橙": "#ff9f43",
    "奶油黄": "#f7d06b",
    "薰衣草": "#b39ddb",
    "葡萄紫": "#a78bfa",
    "森林绿": "#2ecc71",
    "雾蓝": "#9aa7b8",
}

# 旧调用只认 COLORS；保持 12 档色板，别处不要再复制一份。
COLORS = ACCENT_COLORS
DEFAULT_ACCENT = ACCENT_COLORS["初音绿"]
DEFAULT_FONT = "Alibaba PuHuiTi"
DEFAULT_CHAT_FONT = 15
DEFAULT_COVER_MODE = "square"

_DEFAULTS = {
    "accent": DEFAULT_ACCENT,
    "appearance": DEFAULT_APPEARANCE,
    "font": DEFAULT_FONT,
    "chat_font": DEFAULT_CHAT_FONT,
    "card_alpha": 255,
    "bg_image": "",
    "cover_mode": DEFAULT_COVER_MODE,
    "follow_cover": False,
}

#: 每个文件一份缓存：key 是 (mtime_ns, size)。路径也在 key 里，临时文件和真实文件不会串。
_raw_cache: dict[str, tuple[tuple[int, int] | None, dict]] = {}
_cache_lock = threading.RLock()


def _read_raw(path: str | None = None) -> dict:
    target = os.path.abspath(path or FILE)
    key: tuple[int, int] | None = None
    try:
        stat = os.stat(target)
        key = (int(stat.st_mtime_ns), int(stat.st_size))
    except OSError:
        key = None
    with _cache_lock:
        cached = _raw_cache.get(target)
        if cached is not None and cached[0] == key:
            return dict(cached[1])
    data: dict = {}
    if key is not None:
        try:
            with open(target, encoding="utf-8-sig") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
    with _cache_lock:
        _raw_cache[target] = (key, data)
    return dict(data)


def invalidate(path: str | None = None) -> None:
    """丢掉主题缓存；系统深浅色变化或测试切换临时文件时调用。"""
    with _cache_lock:
        if path is None:
            _raw_cache.clear()
        else:
            _raw_cache.pop(os.path.abspath(path), None)


def _safe_appearance(value) -> str:
    text = str(value or DEFAULT_APPEARANCE).strip().lower()
    return text if text in APPEARANCES else DEFAULT_APPEARANCE


def _safe_accent(value) -> str:
    return normalize_color(value, DEFAULT_ACCENT) or DEFAULT_ACCENT


def _safe_chat_font(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(DEFAULT_CHAT_FONT)
    if not math.isfinite(number):
        return float(DEFAULT_CHAT_FONT)
    return max(8.0, min(72.0, number))


def _safe_card_alpha(value) -> int:
    try:
        return max(0, min(255, int(value)))
    except (TypeError, ValueError):
        return 255


def _safe_cover_mode(value) -> str:
    text = str(value or DEFAULT_COVER_MODE).strip().lower()
    return text if text in ("square", "vinyl") else DEFAULT_COVER_MODE


def values(path: str | None = None) -> dict:
    """读主题配置 + 当前解析出的语义令牌；按 mtime_ns + size 缓存，改完立刻生效。"""
    raw = _read_raw(path)
    data = dict(_DEFAULTS)
    data.update(raw)
    data["appearance"] = _safe_appearance(data.get("appearance"))
    data["accent"] = _safe_accent(data.get("accent"))
    data["font"] = str(data.get("font") or DEFAULT_FONT)
    data["chat_font"] = _safe_chat_font(data.get("chat_font"))
    data["card_alpha"] = _safe_card_alpha(data.get("card_alpha"))
    data["bg_image"] = str(data.get("bg_image") or "")
    data["cover_mode"] = _safe_cover_mode(data.get("cover_mode"))
    data["follow_cover"] = bool(data.get("follow_cover"))
    mode = resolve(data["appearance"])
    data["resolved_mode"] = mode
    tokens = palette(mode, data["accent"], data["card_alpha"])
    data.update(tokens)
    data["tokens"] = dict(tokens)
    return data


def _sanitize(key: str, value):
    if key == "appearance":
        return _safe_appearance(value)
    if key == "accent":
        return _safe_accent(value)
    if key == "font":
        return str(value or DEFAULT_FONT)
    if key == "chat_font":
        return _safe_chat_font(value)
    if key == "card_alpha":
        return _safe_card_alpha(value)
    if key == "bg_image":
        return str(value or "")
    if key == "cover_mode":
        return _safe_cover_mode(value)
    if key == "follow_cover":
        return bool(value)
    return value


def _derived_keys() -> set[str]:
    # palette() 里这些别名是由基础色/强调色算出来的，只能运行期存在；
    # 写回 theme.json 会把派生色固化成用户配置，下次换色就对不上了。
    extra = {
        "mode", "resolved_mode", "tokens", "float", "float_tokens", "bubble",
        "bubble_tokens", "accent_soft", "accent_tint", "accent_hover", "accent_on",
        "accent_text",
        "float_bg", "float_text", "float_muted", "float_border",
        "bubble_bg", "bubble_text", "bubble_border",
        "window_bg", "card_bg", "text_primary", "text_muted", "popup_bg",
        "input_bg", "button_bg", "disabled_text", "primary_text",
        "tooltip", "tooltip_text", "tooltip_border",
        "menu", "menu_text", "menu_border", "menu_hover", "menu_hover_text",
        "list_selected", "list_selected_text",
        "nav_text", "nav_selected_text",
        "scroll", "scroll_hover",
    }
    return set(_LIGHT) | set(_DARK) | extra


def update(patch: dict, path: str | None = None) -> dict:
    """合并写入主题：只覆盖 patch 里的键；派生色不落盘，appearance 和未知键原样保留。"""
    target = os.path.abspath(path or FILE)
    data = _read_raw(target)
    derived = _derived_keys()
    # 旧版本可能把派生色写进过文件；保存时一并清掉，未知用户键仍原样保留。
    data = {key: value for key, value in data.items() if key not in derived}
    for key, value in (patch or {}).items():
        if value is None or key in derived:
            continue
        try:
            json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            continue
        data[key] = _sanitize(key, value)
    for key in _DEFAULTS:
        if key in data:
            data[key] = _sanitize(key, data[key])
    wrote = _write(data, target)
    if wrote and _same_path(target, FILE):
        try:
            write_tokens(path=_tokens_target())
        except OSError:
            pass
    return values(target)


def save(data: dict, path: str | None = None) -> dict:
    """兼容旧名字：save 等价于合并写入。"""
    return update(data, path)


def _same_path(first: str, second: str) -> bool:
    return os.path.normcase(os.path.abspath(first)) == os.path.normcase(os.path.abspath(second))


def _tokens_target() -> str:
    """令牌文件跟主题文件放在同一目录；测试只改 FILE 时不会写到真实 data/。"""
    default = os.path.join(HERE, "data", "theme_tokens.json")
    if _same_path(TOKENS_FILE, default):
        return os.path.join(os.path.dirname(os.path.abspath(FILE)), "theme_tokens.json")
    return TOKENS_FILE


def _write(data: dict, path: str | None = None) -> bool:
    target = os.path.abspath(path or FILE)
    parent = os.path.dirname(target) or "."
    tmp = ""
    try:
        os.makedirs(parent, exist_ok=True)
        handle, tmp = tempfile.mkstemp(prefix=os.path.basename(target) + ".", suffix=".tmp",
                                       dir=parent)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, target)
    except OSError:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False
    invalidate(target)
    return True


def accent() -> str:
    return str(values().get("accent") or DEFAULT_ACCENT)


def appearance() -> str:
    """用户选的外观模式（light / dark / system），未设置时保持旧观感（亮面）。"""
    return _safe_appearance(values().get("appearance"))


def read_system_dark() -> bool:
    """Windows 当前是不是深色（AppsUseLightTheme=0）；读不到时按亮色。"""
    try:
        import winreg

        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            value, _kind = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return int(value) == 0
    except Exception:  # noqa: BLE001, S110 - 非 Windows / 没有这个键都退回 Qt 或亮色
        pass
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication

        scheme = QGuiApplication.styleHints().colorScheme()
        if scheme == Qt.ColorScheme.Dark:
            return True
        if scheme == Qt.ColorScheme.Light:
            return False
    except Exception:  # noqa: BLE001, S110 - 没有 QApplication 时读注册表就够
        pass
    return False


def system_mode() -> str:
    """Windows 当前的实际深浅色；取不到时按亮色。"""
    return "dark" if read_system_dark() else "light"


def resolve(mode: str | None = None, system_dark: bool | None = None) -> str:
    """把 light/dark/system 解析成实际的 light/dark。"""
    value = str(mode or appearance()).strip().lower()
    if value in ("light", "dark"):
        return value
    if system_dark is not None:
        return "dark" if bool(system_dark) else "light"
    return system_mode()


def resolved_mode(appearance_value: str | None = None,
                  system_dark: bool | None = None) -> str:
    """对外的三态解析入口：只返回 light/dark，非法值安全回退到实际系统模式。"""
    return resolve(appearance_value, system_dark)


def cover_mode() -> str:
    return str(values().get("cover_mode") or DEFAULT_COVER_MODE)


def font_name() -> str:
    return str(values().get("font") or DEFAULT_FONT)


def chat_font() -> int:
    try:
        return int(values().get("chat_font") or DEFAULT_CHAT_FONT)
    except (TypeError, ValueError):
        return DEFAULT_CHAT_FONT


def signature(mode: str | None = None, accent_color: str | None = None,
              appearance_value: str | None = None, **kwargs) -> tuple:
    """主题“有没有变”的统一指纹：模式、字体、背景、强调色和关键令牌都算。"""
    accent_color = kwargs.get("accent", accent_color)
    appearance_value = kwargs.get("appearance", appearance_value)
    data = values()
    app = _safe_appearance(appearance_value if appearance_value is not None
                           else data.get("appearance"))
    actual = resolve(mode if mode is not None else app)
    color = _safe_accent(accent_color or data.get("accent"))
    tokens = palette(actual, color, data.get("card_alpha"))
    return (
        color,
        app,
        actual,
        str(data.get("font") or ""),
        data.get("chat_font"),
        data.get("card_alpha"),
        str(data.get("bg_image") or ""),
        str(data.get("cover_mode") or ""),
        bool(data.get("follow_cover")),
        tokens["window"],
        tokens["card"],
        tokens["text"],
        tokens["muted"],
        tokens["border"],
        tokens["input_border"],
        tokens["accent_text"],
        tokens["accent_on"],
        tokens["accent_hover"],
        tokens["accent_tint"],
    )


# ---------- 颜色工具 ----------


def _parse_rgb(text: str) -> tuple[int, int, int] | None:
    value = text.strip()
    if value.startswith("#"):
        body = value[1:]
        if len(body) == 3:
            body = "".join(char * 2 for char in body)
        elif len(body) == 4:
            body = "".join(char * 2 for char in body[:3])
        elif len(body) not in (6, 8):
            return None
        if len(body) == 8:
            body = body[:6]
        try:
            return tuple(int(body[index:index + 2], 16) for index in (0, 2, 4))
        except (TypeError, ValueError):
            return None
    lowered = value.lower()
    if lowered.startswith(("rgb(", "rgba(")):
        inside = value[value.index("(") + 1:value.rindex(")")]
        parts = [part.strip() for part in inside.split(",")]
        if len(parts) not in (3, 4):
            return None
        try:
            channels = [float(part) for part in parts[:3]]
            if any(part < 0 or part > 255 for part in channels):
                return None
            if len(parts) == 4:
                alpha = float(parts[3])
                if alpha < 0 or alpha > 255:
                    return None
            return tuple(round(part) for part in channels)
        except (TypeError, ValueError):
            return None
    return None


def is_color(value) -> bool:
    """颜色格式校验：支持 #RGB/#RGBA/#RRGGBB/#RRGGBBAA 与 rgb()/rgba()。"""
    if not isinstance(value, str):
        return False
    if _parse_rgb(value) is not None:
        return True
    if value.strip().lower().startswith(("rgb(", "rgba(")):
        return _parse_rgb(value) is not None
    return False


def normalize_color(value, default: str | None = None) -> str | None:
    """规范成小写 #rrggbb；强调色/文字色不使用透明度。"""
    parsed = _parse_rgb(value) if isinstance(value, str) else None
    if parsed is None:
        return default
    return _hex(parsed)


def _rgb(color: str) -> tuple[int, int, int]:
    return _parse_rgb(str(color)) or (0, 0, 0)


def hex_to_rgb(color: str) -> tuple[int, int, int]:
    """公开的 RGB 解析：颜色非法时退回 (0,0,0)，界面绘制不必再写一份。"""
    return _rgb(color)


def _luminance(color: str) -> float:
    def channel(value: float) -> float:
        value = max(0.0, min(255.0, float(value))) / 255.0
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = (channel(part) for part in _rgb(color))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def relative_luminance(color: str) -> float:
    return _luminance(color)


def contrast(first: str, second: str) -> float:
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def contrast_ratio(first: str, second: str) -> float:
    return contrast(first, second)


def _hex(color: tuple) -> str:
    return "#{:02x}{:02x}{:02x}".format(
        *(max(0, min(255, round(part))) for part in color))


def _blend(first: str, second: str, ratio: float) -> str:
    a, b = _rgb(first), _rgb(second)
    ratio = max(0.0, min(1.0, float(ratio)))
    return _hex(tuple(a[index] * (1 - ratio) + b[index] * ratio for index in range(3)))


def blend(first: str, second: str, ratio: float) -> str:
    """把 first 按 ratio 混向 second；按钮 hover/pressed 等状态色都从这里来。"""
    return _blend(first, second, ratio)


def _rgba(color: str, alpha: int) -> str:
    red, green, blue = _rgb(color)
    return f"rgba({red},{green},{blue},{max(0, min(255, int(alpha)))})"


def accent_on(color: str | None = None, **kwargs) -> str:
    """强调色实底上的文字色：白字/黑字取对比度高的那个。"""
    color = kwargs.get("accent", color)
    accent_color = _safe_accent(color or accent())
    black, white = "#000000", "#ffffff"
    return white if contrast(white, accent_color) >= contrast(black, accent_color) else black


def _accent_hover(accent_color: str, on_color: str) -> str:
    toward = "#ffffff" if on_color == "#000000" else "#000000"
    for ratio in (0.12, 0.08, 0.16, 0.20, 0.04):
        candidate = _blend(accent_color, toward, ratio)
        if candidate != accent_color and contrast(on_color, candidate) >= 4.5:
            return candidate
    return accent_color


def accent_hover(color: str | None = None, **kwargs) -> str:
    """强调色实底 hover：往与文字相反的方向推，始终保持文字 ≥ 4.5。"""
    color = kwargs.get("accent", color)
    accent_color = _safe_accent(color or accent())
    return _accent_hover(accent_color, accent_on(accent_color))


def _accent_tint(accent_color: str, mode: str) -> str:
    base = _DARK if mode == "dark" else _LIGHT
    initial = 0.30 if mode == "dark" else 0.14
    for step in range(15):
        ratio = max(0.04, initial - step * 0.02)
        candidate = _blend(base["card"], accent_color, ratio)
        if candidate != base["card"] and contrast(base["text"], candidate) >= 4.5:
            return candidate
    return base["card"]


def accent_tint(color: str | None = None, mode: str | None = None, **kwargs) -> str:
    """选中底：强调色低比例混进卡片色，保证正文在选中底上仍然可读。"""
    color = kwargs.get("accent", color)
    accent_color = _safe_accent(color or accent())
    return _accent_tint(accent_color, resolve(mode))


def accent_text(color: str | None = None, mode: str | None = None, **kwargs) -> str:
    """强调色当文字用时的颜色：在窗口和卡片上都保证对比度 >= 4.5。"""
    color = kwargs.get("accent", color)
    if isinstance(color, str) and color in APPEARANCES and (
            mode is None or is_color(mode)):
        color, mode = mode, color
    accent_color = _safe_accent(color or accent())
    base = _base(resolve(mode))
    backgrounds = (base["window"], base["card"])

    def readable(candidate: str) -> bool:
        return all(contrast(candidate, background) >= 4.5 for background in backgrounds)

    if readable(accent_color):
        return accent_color
    target = base["text"]
    for step in range(1, 41):
        candidate = _blend(accent_color, target, step / 40.0)
        if readable(candidate):
            return candidate
    return target


# ---------- 语义令牌 ----------

_LIGHT = {
    "window": "#f5f5f7",
    "card": "#ffffff",
    "text": "#1d1d1f",
    "muted": "#5f5f66",
    "faint": "#86868b",
    "border": "#e5e5ea",
    "hairline": "rgba(0,0,0,18)",
    "button": "#ffffff",
    "button_text": "#1d1d1f",
    "button_hover": "#f2f2f7",
    "button_pressed": "#e8e8ed",
    "button_border": "#d8d8de",
    "input": "#ffffff",
    "input_text": "#1d1d1f",
    "input_border": "#6b7280",
    "placeholder": "#86868b",
    "popup": "#ffffff",
    "popup_text": "#1d1d1f",
    "popup_border": "#e2e2e8",
    "popup_hover": "#f0f0f4",
    "disabled": "#66666c",
    "disabled_bg": "#f2f2f5",
    "list_bg": "#ffffff",
    "list_hover": "#f2f2f7",
    "shadow": "rgba(0,0,0,30)",
    "danger": "#c1121f",
    "warning": "#7a5a14",
    "warning_bg": "#fff7e6",
    "warning_border": "#ffe0a3",
    "success": "#1f7a43",
    "qr": "#ffffff",
}

_DARK = {
    "window": "#171719",
    "card": "#232326",
    "text": "#f2f2f5",
    "muted": "#b9b9c1",
    "faint": "#9898a1",
    "border": "#3a3a41",
    "hairline": "rgba(255,255,255,24)",
    "button": "#2a2a2e",
    "button_text": "#f2f2f5",
    "button_hover": "#34343a",
    "button_pressed": "#3e3e45",
    "button_border": "#4a4a52",
    "input": "#2a2a2e",
    "input_text": "#f2f2f5",
    "input_border": "#92929c",
    "placeholder": "#9898a1",
    "popup": "#2c2c31",
    "popup_text": "#f2f2f5",
    "popup_border": "#45454d",
    "popup_hover": "#3a3a41",
    "disabled": "#9a9aa4",
    "disabled_bg": "#26262a",
    "list_bg": "#232326",
    "list_hover": "#2f2f35",
    "shadow": "rgba(0,0,0,120)",
    "danger": "#ff7b72",
    "warning": "#ffd479",
    "warning_bg": "#332a12",
    "warning_border": "#6b5518",
    "success": "#6fdc8c",
    "qr": "#ffffff",
}


def _base(mode: str | None) -> dict:
    return _DARK if resolve(mode) == "dark" else _LIGHT


def palette(mode: str | None = None, accent_color: str | None = None,
            card_alpha: int | None = None, **kwargs) -> dict:
    """语义令牌：界面只从这里取色，不再写具体色值。"""
    if accent_color is None:
        accent_color = kwargs.get("accent")
    if mode is not None and is_color(mode) and accent_color is None:
        mode, accent_color = None, mode
    actual = resolve(mode)
    base = dict(_base(actual))
    accent_value = _safe_accent(accent_color or accent())
    alpha = 255 if card_alpha is None else _safe_card_alpha(card_alpha)
    dark = actual == "dark"
    on_color = accent_on(accent_value)
    tint = _accent_tint(accent_value, actual)
    hover = _accent_hover(accent_value, on_color)
    card = base["card"] if alpha >= 255 else _rgba(base["card"], alpha)
    float_bg = _rgba(base["card"], 246)
    bubble_bg = _rgba(base["card"], 246 if dark else 240)
    base.update({
        "mode": actual,
        "accent": accent_value,
        "accent_on": on_color,
        "accent_text": accent_text(accent_value, actual),
        "accent_hover": hover,
        "accent_tint": tint,
        "accent_soft": tint,
        "card": card,
        "float": float_bg,
        "float_tokens": {
            "bg": float_bg,
            "text": base["text"],
            "muted": base["muted"],
            "border": base["border"],
        },
        "float_bg": float_bg,
        "float_text": base["text"],
        "float_muted": base["muted"],
        "float_border": base["border"],
        "bubble": bubble_bg,
        "bubble_tokens": {
            "bg": bubble_bg,
            "text": base["text"],
            "border": base["border"],
        },
        "bubble_bg": bubble_bg,
        "bubble_text": base["text"],
        "bubble_border": base["border"],
        "tooltip": base["popup"],
        "tooltip_text": base["popup_text"],
        "tooltip_border": base["popup_border"],
        "menu": base["popup"],
        "menu_text": base["popup_text"],
        "menu_border": base["popup_border"],
        "menu_hover": tint,
        "menu_hover_text": base["text"],
        "list_selected": tint,
        "list_selected_text": base["text"],
        "nav_text": base["muted"],
        "nav_selected_text": on_color,
        "scroll": base["border"],
        "scroll_hover": base["faint"],
        "primary_text": on_color,
        # 兼容按“背景”命名的调用方；值都与上面的短名一致。
        "window_bg": base["window"],
        "card_bg": card,
        "text_primary": base["text"],
        "text_muted": base["muted"],
        "popup_bg": base["popup"],
        "input_bg": base["input"],
        "button_bg": base["button"],
        "disabled_text": base["disabled"],
    })
    return base


def scrollbar_qss(mode: str | None = None, accent_color: str | None = None) -> str:
    tokens = palette(mode, accent_color)
    handle = tokens["scroll"]
    hover = tokens["scroll_hover"]
    return (
        "QScrollBar:vertical{background:transparent;width:8px;margin:2px 2px 2px 0;}"
        f"QScrollBar::handle:vertical{{background:{handle};border-radius:4px;min-height:36px;}}"
        f"QScrollBar::handle:vertical:hover{{background:{hover};}}"
        "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}"
        "QScrollBar::add-page,QScrollBar::sub-page{background:transparent;}"
        "QScrollBar:horizontal{background:transparent;height:8px;margin:0 2px 2px 2px;}"
        f"QScrollBar::handle:horizontal{{background:{handle};border-radius:4px;min-width:36px;}}"
        f"QScrollBar::handle:horizontal:hover{{background:{hover};}}"
        "QScrollBar::add-line:horizontal,QScrollBar::sub-line:horizontal{width:0;}"
    )


# ---------- 外部桌宠令牌 ----------

_TOKEN_KEYS = (
    "appearance", "resolved_mode", "accent", "accent_on", "accent_text",
    "bubble_bg", "bubble_text", "border",
)


def tokens(mode: str | None = None, accent: str | None = None,
           appearance: str | None = None, accent_color: str | None = None,
           appearance_value: str | None = None) -> dict:
    """给外部桌宠的 8 个字段；不含字体/背景图/未知配置。"""
    current = values()
    if appearance is None and appearance_value is None:
        app = _safe_appearance(mode if mode in APPEARANCES else current.get("appearance"))
    else:
        app = _safe_appearance(appearance if appearance is not None else appearance_value)
    actual = resolve(mode if mode is not None else app)
    color = _safe_accent(accent if accent is not None else
                         accent_color if accent_color is not None
                         else current.get("accent"))
    palette_value = palette(actual, color)
    return {
        "appearance": app,
        "resolved_mode": actual,
        "accent": palette_value["accent"],
        "accent_on": palette_value["accent_on"],
        "accent_text": palette_value["accent_text"],
        "bubble_bg": palette_value["bubble_bg"],
        "bubble_text": palette_value["bubble_text"],
        "border": palette_value["border"],
    }


def write_tokens(path: str | None = None, mode: str | None = None,
                 accent: str | None = None, appearance: str | None = None,
                 accent_color: str | None = None,
                 appearance_value: str | None = None) -> dict:
    """写 data/theme_tokens.json（原子替换），返回实际写入的 8 个字段。"""
    payload = tokens(mode, accent, appearance, accent_color, appearance_value)
    _write(payload, path or _tokens_target())
    return payload


def qss(template: str, mode: str | None = None, accent: str | None = None,
        accent_color: str | None = None) -> str:
    """QSS 占位替换：{text}/{accent_text}/%ACCENT%/$accent_tint 等。"""
    actual = resolve(mode)
    token = palette(actual, accent if accent is not None else accent_color)
    token["mode"] = actual
    token["appearance"] = appearance()
    text = str(template or "")
    for key in sorted(token, key=len, reverse=True):
        value = token[key]
        if isinstance(value, dict):
            continue
        rendered = str(value)
        text = text.replace("{{" + key + "}}", rendered)
        text = text.replace("{" + key + "}", rendered)
        text = text.replace("{" + key.upper() + "}", rendered)
        text = text.replace("%" + key.upper() + "%", rendered)
        text = text.replace("@" + key.upper() + "@", rendered)
        text = text.replace("@" + key + "@", rendered)
        text = text.replace("$" + key.upper(), rendered)
        text = text.replace("$" + key, rendered)
    return text.replace("{{", "{").replace("}}", "}")


qss_replace = qss


def install_system_watcher(callback=None, parent=None, interval_ms: int = 2000):
    """可选：接 QStyleHints.colorSchemeChanged + 低频轮询注册表。

    任何一次触发都先用 read_system_dark() 读真实系统，再回调 new_mode；
    不在这里改注册表，也不在离屏环境假装切换。
    """
    try:
        from PySide6.QtCore import QObject, QTimer
        from PySide6.QtGui import QGuiApplication
    except Exception:  # noqa: BLE001 - 没有 Qt 时不装监视器
        return None
    app = QGuiApplication.instance()
    if app is None:
        return None

    class _SystemWatcher(QObject):
        def __init__(self) -> None:
            super().__init__(parent or app)
            self._last = read_system_dark()
            self._timer = QTimer(self)
            self._timer.setInterval(max(500, int(interval_ms)))
            self._timer.timeout.connect(self.check)
            hints = app.styleHints() if hasattr(app, "styleHints") else None
            if hints is not None and hasattr(hints, "colorSchemeChanged"):
                hints.colorSchemeChanged.connect(self.check)
            self._timer.start()

        def check(self, *_args) -> None:
            actual = read_system_dark()
            if actual == self._last:
                return
            self._last = actual
            mode = "dark" if actual else "light"
            try:
                write_tokens()
            except OSError:
                pass
            if callback is not None:
                try:
                    callback(mode)
                except Exception:  # noqa: BLE001, S110 - 回调失败不能拖垮事件循环
                    pass
            try:
                from lib import theme_bus

                theme_bus.broadcast(reason="system")
            except Exception:  # noqa: BLE001, S110 - 没有窗口/广播失败不影响系统色跟随
                pass

    return _SystemWatcher()
