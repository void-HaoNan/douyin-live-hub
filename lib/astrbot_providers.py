"""读 AstrBot 的模型提供商配置（只做数据层同步，不动它的运行链路）。

设置页里识图/ASR/嵌入这些「填 API」的字段，AstrBot 那边本来就有一份；
这里把同一份数据读出来给控制台用，避免两边各填一次、改了一边另一边还是旧的。

数据来自 AstrBot 的 cmd_config.json：
- provider_sources[]：id → key（数组，取第一条）、api_base
- provider[]：具体模型，用 provider_source_id / provider 指回某个来源
"""
from __future__ import annotations

import json
import os

DEFAULT_CONFIG = os.path.join(os.path.expanduser("~"), "data", "cmd_config.json")


def config_path() -> str:
    """AstrBot 配置路径：优先设置里的 path.astrbot_root，其次用户目录下的 data。"""
    try:
        from lib import settings

        root = str(settings.get("path.astrbot_root") or "").strip()
        if root:
            candidate = os.path.join(root, "cmd_config.json")
            if os.path.isfile(candidate):
                return candidate
    except Exception:  # noqa: BLE001, S110 - 读不到设置就用默认路径
        pass
    return DEFAULT_CONFIG


def load(path: str | None = None) -> dict:
    candidate = path or config_path()
    try:
        with open(candidate, "r", encoding="utf-8") as handle:
            return json.load(handle) or {}
    except (OSError, ValueError):
        return {}


def sources(cfg: dict) -> dict:
    """来源 id → {base, key}。key 取数组第一条。"""
    found = {}
    for item in (cfg or {}).get("provider_sources") or []:
        keys = item.get("key") or []
        if isinstance(keys, str):
            keys = [keys]
        found[str(item.get("id") or "")] = {
            "base": str(item.get("api_base") or "").strip(),
            "key": str(keys[0]).strip() if keys else "",
        }
    return found


def kind_of(item: dict) -> str:
    """把一个 provider 归成 vision / asr / embedding / chat。"""
    text = " ".join(str(item.get(name) or "") for name in
                    ("type", "provider_type", "model", "id")).lower()
    modalities = str(item.get("modalities") or "").lower()
    if "embedding" in text:
        return "embedding"
    if "whisper" in text or "stt" in text or "asr" in text:
        return "asr"
    if "image" in modalities or "vl" in text or "4v" in text:
        return "vision"
    return "chat"


def providers(cfg: dict) -> list:
    """解析后的 provider 列表：id / kind / model / base / key。"""
    src = sources(cfg)
    result = []
    for item in (cfg or {}).get("provider") or []:
        if not item.get("enable", True):
            continue
        rid = str(item.get("provider_source_id") or item.get("provider") or "")
        base = str(item.get("api_base") or item.get("embedding_api_base") or "").strip()
        key = str(item.get("embedding_api_key") or "").strip()
        if not base or not key:
            fallback = src.get(rid) or {}
            base = base or str(fallback.get("base") or "")
            key = key or str(fallback.get("key") or "")
        result.append({
            "id": str(item.get("id") or ""),
            "kind": kind_of(item),
            "model": str(item.get("model") or item.get("embedding_model") or ""),
            "base": base,
            "key": key,
        })
    return result


def pick(kind: str, cfg: dict | None = None) -> dict | None:
    """挑一个该类别的 provider（有 key 的优先）。

    识图单独排一下序：模型名里带 vl / 4v 的才是真看图模型，
    别被带 image 标记的聊天模型抢先（AstrBot 里就有一个 glm-5.3-flash 被标了图）。
    """
    items = [item for item in providers(cfg if cfg is not None else load())
             if item["kind"] == kind]
    if kind == "vision":
        strong = [item for item in items
                  if "vl" in item["model"].lower() or "4v" in item["model"].lower()]
        items = strong + [item for item in items if item not in strong]
    with_key = [item for item in items if item["key"]]
    return (with_key or items or [None])[0]


def summary(cfg: dict | None = None) -> str:
    """给设置页显示的一行小字：识图 / ASR / 嵌入 各用了哪个模型。"""
    parts = []
    for kind, title in (("vision", "识图"), ("asr", "语音识别"), ("embedding", "嵌入")):
        chosen = pick(kind, cfg) if cfg is not None else pick(kind)
        if chosen:
            parts.append(f"{title} {chosen['model'] or chosen['id']}")
    return "AstrBot 里现在用的是：" + " ／ ".join(parts) if parts else ""
