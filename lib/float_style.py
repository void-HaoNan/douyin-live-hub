"""悬浮窗背景样式的唯一入口。

播放器悬浮窗、对话悬浮窗、以及控制台的「主题设置」面板，全都读写这一份：

    data/float_style.json  {"background": "card" | "ghost" | "green" | "black"}

- card：卡片底（默认），亮暗跟随 lib.theme 解析后的外观；
- ghost：不画底，窗口本身透明；OBS 用「允许窗口透明」直接 alpha 混合
- green / black：纯色底，给 OBS 色度键 / 色彩键抠

文件改完保存即生效（调用方按 mtime 重读），不用重启窗口。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading

from lib import apppaths, theme

FILE = os.path.join(apppaths.app_dir(), "data", "float_style.json")

MODES = ("card", "ghost", "green", "black")
DEFAULT_FONT = 16
MIN_FONT, MAX_FONT = 10, 30


def _mode(mode) -> str:
    value = str(mode or "card")
    return value if value in MODES else "card"


def _read_json(path: str | None = None) -> dict:
    target = path or FILE
    try:
        with open(target, encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def read(path: str | None = None) -> str:
    return _mode(_read_json(path).get("background"))


def write(mode: str, path: str | None = None) -> None:
    data = _read_json(path)
    data["background"] = _mode(mode)
    _write_json(data, path)


def read_font(path: str | None = None) -> int:
    try:
        value = int(_read_json(path).get("font_size") or DEFAULT_FONT)
    except (TypeError, ValueError):
        return DEFAULT_FONT
    return max(MIN_FONT, min(MAX_FONT, value))


def write_font(size: int, path: str | None = None) -> None:
    try:
        number = int(size)
    except (TypeError, ValueError):
        number = DEFAULT_FONT
    data = _read_json(path)
    data["font_size"] = max(MIN_FONT, min(MAX_FONT, number))
    _write_json(data, path)


def read_bg_image(path: str | None = None) -> str:
    """悬浮窗自己的背景图（可选）；没设置就是空串。"""
    data = _read_json(path)
    return str(data.get("bg_image") or data.get("background_image") or "")


def write_bg_image(image: str, path: str | None = None) -> None:
    data = _read_json(path)
    data["bg_image"] = str(image or "")
    _write_json(data, path)


# 旧调用名，保留一个入口，别处不用再写第二份。
read_background_image = read_bg_image
write_background_image = write_bg_image


def _write_json(data: dict, path: str | None = None) -> bool:
    target = os.path.abspath(path or FILE)
    parent = os.path.dirname(target) or "."
    tmp = ""
    try:
        os.makedirs(parent, exist_ok=True)
        handle, tmp = tempfile.mkstemp(prefix=os.path.basename(target) + ".",
                                       suffix=".tmp", dir=parent)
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
    with _op_lock:
        _op_cache.pop(target, None)
    return True


DEFAULT_OPACITY = 88          # 悬浮窗背景不透明度 0-100，两个悬浮窗共用这一个旋钮
_op_cache: dict[str, tuple[tuple[int, int] | None, int]] = {}
_op_lock = threading.RLock()


def read_opacity(path: str | None = None) -> int:
    """背景不透明度（0-100）。按 mtime_ns + size 缓存，paintEvent 每帧调也不反复读盘。"""
    target = os.path.abspath(path or FILE)
    key: tuple[int, int] | None = None
    try:
        stat = os.stat(target)
        key = (int(stat.st_mtime_ns), int(stat.st_size))
    except OSError:
        key = None
    with _op_lock:
        cached = _op_cache.get(target)
        if cached is not None and cached[0] == key:
            return cached[1]
    value = DEFAULT_OPACITY
    if key is not None:
        try:
            raw = _read_json(target).get("opacity")
            # 注意：0 是合法值（全透明），不能用 or 兜底，否则 0 会被吞成默认值
            value = DEFAULT_OPACITY if raw is None else max(0, min(100, int(raw)))
        except (TypeError, ValueError):
            value = DEFAULT_OPACITY
    with _op_lock:
        _op_cache[target] = (key, value)
    return value


def write_opacity(value: int, path: str | None = None) -> None:
    data = _read_json(path)
    try:
        data["opacity"] = max(0, min(100, int(value)))
    except (TypeError, ValueError):
        data["opacity"] = DEFAULT_OPACITY
    _write_json(data, path)


# ---------- 语义色板 ----------


def _resolved(appearance=None) -> str:
    if isinstance(appearance, str) and appearance in ("light", "dark"):
        return appearance
    if isinstance(appearance, str) and appearance == "system":
        return theme.resolve("system")
    return theme.resolve()


def _fixed_palette(mode: str) -> dict:
    return {
        "fg": (255, 255, 255),
        "meta": (255, 255, 255, 205),
        "dim": (255, 255, 255, 158),
        "head": (255, 255, 255, 225),
        "track": (255, 255, 255, 66),
        "line": (255, 255, 255, 84),
        # 透明模式也留一层很淡的暗纱：纯透明压在亮窗口上会像「窗口消失了」，
        # 这层 27% 的黑既能看清文字，OBS 抓过去也还是透明优先。
        "card_bg": (0, 0, 0, 70) if mode == "ghost" else (
            (0, 177, 64, 255) if mode == "green" else (0, 0, 0, 255)),
        "border": (255, 255, 255, 40),
    }


def _card_palette(appearance=None) -> dict:
    mode = _resolved(appearance)
    tokens = theme.palette(mode, theme.accent())
    card = theme.hex_to_rgb(tokens["card"])
    return {
        "fg": theme.hex_to_rgb(tokens["text"]),
        "meta": theme.hex_to_rgb(tokens["muted"]),
        "dim": theme.hex_to_rgb(tokens["disabled"]),
        "head": theme.hex_to_rgb(tokens["muted"]),
        "track": theme.hex_to_rgb(tokens["border"]),
        "line": theme.hex_to_rgb(tokens["border"]),
        "card_bg": tuple(card) + (246,),
        "border": theme.hex_to_rgb(tokens["border"]),
    }


def palette(mode: str, appearance=None) -> dict:
    """文字与线条颜色；两种窗口共用，避免各写一套。

    卡片模式跟随 lib.theme 解析出来的亮/暗；ghost/green/black 是 OBS 键控用的
    固定高对比策略，不随主题变化。旧调用 palette(mode) 仍然有效。
    """
    actual = _mode(mode)
    if actual == "card":
        return _card_palette(appearance)
    return _fixed_palette(actual)


def card_bg_rgba(mode: str, appearance=None, path: str | None = None) -> tuple:
    """悬浮窗卡片背景色的唯一出口：播放器悬浮和对话悬浮都调它，保证同一种实现。

    card 的底色跟着全局不透明度旋钮走；ghost 是真透明（alpha 留 1，保证鼠标命中），
    green / black 是 OBS 色度键/色彩键用的，必须纯色不透明，也不吃旋钮。
    """
    actual = _mode(mode)
    if actual == "green":
        return (0, 177, 64, 255)
    if actual == "black":
        return (0, 0, 0, 255)
    if actual == "ghost":
        return (0, 0, 0, 1)
    alpha = round(255 * read_opacity(path) / 100.0)
    tokens = theme.palette(_resolved(appearance), theme.accent())
    red, green, blue = theme.hex_to_rgb(tokens["card"])
    return (red, green, blue, alpha)


def is_dark(mode: str, appearance=None) -> bool:
    """非卡片背景一律用浅色字 + 投影；卡片跟随当前解析出的主题深浅。"""
    actual = _mode(mode)
    if actual == "card":
        return _resolved(appearance) == "dark"
    return True
