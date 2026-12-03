"""从 AstrBot 的 provider 配置里取「可选提供商」，给控制台做下拉。

目标：设置里不再自己填地址/key/模型，只选「用 AstrBot 的哪个提供商」。
AstrBot 那边换模型、换 key，我们下次读到的就是新的，不用两边改。

- chat：能出文字的提供商（modalities 含 text）
- vision：能看图的提供商（modalities 含 image）
- 解析出 (base, key, model)：来源是 provider_sources 里的 api_base/key + provider 的 model
"""

from __future__ import annotations

import json
import os


def config_path() -> str:
    """AstrBot 的配置（跟着用户走，不写死盘符）。"""
    return os.path.join(os.path.expanduser("~"), "data", "cmd_config.json")


def read_config() -> dict:
    try:
        with open(config_path(), encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _sources(cfg: dict) -> dict:
    rows = {}
    for src in cfg.get("provider_sources") or []:
        key = str(src.get("id") or "")
        if not key:
            continue
        raw_key = src.get("key")
        rows[key] = {
            "base": str(src.get("api_base") or "").rstrip("/"),
            "key": raw_key[0] if isinstance(raw_key, list) and raw_key else str(raw_key or ""),
        }
    return rows


def _entries(cfg: dict) -> list[dict]:
    return [p for p in (cfg.get("provider") or []) if isinstance(p, dict)]


def _conn(entry: dict, sources: dict) -> dict:
    """一个 provider 条目 → {base,key,model,id}；带 api_key 的直接用，否则查来源。"""
    source = sources.get(str(entry.get("provider_source_id") or "")) or {}
    return {
        "id": str(entry.get("id") or ""),
        "base": str(entry.get("api_base") or source.get("base") or "").rstrip("/"),
        "key": str(entry.get("api_key") or source.get("key") or ""),
        "model": str(entry.get("model") or ""),
    }


def providers(kind: str = "chat") -> list[dict]:
    """列出某类提供商（chat/vision），返回 [{id, model, base, key}]。

    只认对话/视觉：语音转写（speech_to_text）、语音合成、embedding、rerank 都不算，
    否则下拉里会混进 STT 的条目（它们没有 modalities 字段）。
    """
    cfg = read_config()
    sources = _sources(cfg)
    skip_types = {"speech_to_text", "text_to_speech", "embedding", "rerank"}
    out: list[dict] = []
    seen: set[str] = set()
    for entry in _entries(cfg):
        if entry.get("enable") is False:
            continue
        if str(entry.get("provider_type") or "") in skip_types:
            continue
        if str(entry.get("type") or "").endswith(("_stt_api", "_tts_api")):
            continue
        modalities = [str(m) for m in (entry.get("modalities") or [])]
        wanted = "image" if kind == "vision" else "text"
        if modalities and wanted not in modalities:
            continue
        if not modalities and kind != "chat":
            continue
        conn = _conn(entry, sources)
        if not (conn["base"] and conn["model"]):
            continue
        if conn["id"] in seen:
            continue          # 配置里同 id 有重复条目，只留一条
        seen.add(conn["id"])
        out.append(conn)
    return out


def conn(provider_id: str, kind: str = "chat") -> dict:
    """按 id 取一个提供商的连接信息；找不到返回空 dict。"""
    provider_id = str(provider_id or "").strip()
    for row in providers(kind):
        if row["id"] == provider_id:
            return row
    return {}


def _short_label(row: dict) -> str:
    """下拉里显示的一行字：提供商 · 模型名。

    以前直接拿 model 当标签，`Qwen/Qwen3-VL-8B-Instruct` 会被下拉框裁成
    「Qwen/Qwe...Instruct」，而且文字聊天和识图两个下拉看起来一模一样，分不清哪个是哪个。
    """
    model = str(row.get("model") or row.get("id") or "")
    model = model.rsplit("/", 1)[-1]
    source = str(row.get("id") or "").split("/")[0]
    label = f"{source} · {model}" if source and source not in ("", "自定义") else model
    return label if len(label) <= 36 else label[:35] + "…"


def choices(kind: str = "chat") -> list[tuple[str, str]]:
    """给设置页下拉用的 [(值, 显示文本)]，第一项是「跟 AstrBot 当前默认」。"""
    rows = [("", "跟 AstrBot 当前默认")]
    for row in providers(kind):
        rows.append((row["id"], _short_label(row)))
    return rows


#: STT 兼容插件的设置文件：腾讯/豆包/讯飞的密钥都在这里（提供商条目里没有 api_key）
STT_PLUGIN_CFG = os.path.join(os.path.expanduser("~"), "data", "config",
                              "astrbot_plugin_stt_compat_config.json")

#: 中台自带的四家语音识别：密钥只从 AstrBot 的 stt_compat 插件配置读（2026-11-14 起）。
#: settings 元组保留但为空：本地设置页不再有密钥输入框，避免两个入口改同一件事。
#: settings 是设置键的顺序，row 里按 key/key2/key3 返回：
#:   小米/豆包：key=唯一密钥；腾讯：key=SecretId, key2=SecretKey；
#:   讯飞：key=APPID, key2=APIKey, key3=APISecret。
BUILTIN_STT = (
    {"id": "mimo_stt", "type": "mimo_stt_api", "model": "小米 mimo-v2.5-asr（仅整段）",
     "base": "https://api.xiaomimimo.com/v1",
     "settings": ()},
    {"id": "doubao_asr", "type": "doubao_asr_file", "model": "豆包（录音文件+流式）",
     "base": "", "resource": "volc.seedasr.auc",
     "settings": ()},
    {"id": "tencent_asr", "type": "tencent_asr_api3", "model": "腾讯云（一句话+实时流式）",
     "base": "", "settings": ()},
    {"id": "xunfei_asr", "type": "xunfei_iat_ws", "model": "讯飞（听写 WebSocket）",
     "base": "", "settings": ()},
)

#: AstrBot 那份配置里，四家各自的密钥字段（中台设置没填时兜底；小米在提供商条目里）
ASTRBOT_STT_KEY = {
    "doubao_asr": ("doubao_api_key",),
    "tencent_asr": ("tencent_secret_id", "tencent_secret_key"),
    "xunfei_asr": ("xunfei_app_id", "xunfei_api_key", "xunfei_api_secret"),
}


def _plugin_cred(field: str) -> str:
    """从 STT 兼容插件的设置里取一个密钥字段；读不到返回空串。"""
    if not field:
        return ""
    try:
        with open(STT_PLUGIN_CFG, encoding="utf-8-sig") as handle:
            data = json.load(handle) or {}
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get(field) or "").strip()


def _setting_text(key: str) -> str:
    """读中台设置里的密钥；读不到（比如测试环境没有注册表）返回空串。"""
    try:
        from lib import settings

        return str(settings.get(key) or "").strip()
    except Exception:  # noqa: BLE001 - 设置读不到就退回 AstrBot 那份
        return ""


def _astrbot_stt_keys(provider_id: str, entry: dict | None) -> list[str]:
    """AstrBot 里这一家的密钥：先看提供商条目自己的 api_key，再看插件设置页。"""
    entry = entry or {}
    if provider_id == "mimo_stt":
        raw = str(entry.get("api_key") or "").strip()
        return [raw]
    fields = ASTRBOT_STT_KEY.get(provider_id, ())
    values = [_plugin_cred(name) for name in fields]
    if not any(values):
        raw = str(entry.get("api_key") or "").strip()
        if raw:
            values = raw.split(":") + [""] * 3     # 兼容 api_key="SecretId:SecretKey"
    return values


def _builtin_row(definition: dict, entry: dict | None) -> dict:
    """内置一家的完整描述：密钥优先设置页，缺哪段就用 AstrBot 那段补哪段。"""
    mine = [_setting_text(key) for key in definition["settings"]]
    fallback = _astrbot_stt_keys(definition["id"], entry)
    keys = [(mine[i] if i < len(mine) else "") or (fallback[i] if i < len(fallback) else "")
            for i in range(3)]
    row = {"id": definition["id"], "type": definition["type"],
           "model": definition["model"], "base": definition["base"],
           "resource": definition.get("resource", ""),
           "key": keys[0], "key2": keys[1], "key3": keys[2],
           "source": "中台内置"}
    if entry:
        # AstrBot 里有同 id 的：地址/模型按它的来（用户可能在那边改过）
        if str(entry.get("api_base") or "").strip():
            row["base"] = str(entry["api_base"]).rstrip("/")
        if str(entry.get("model") or "").strip():
            row["model"] = str(entry["model"])
        if str(entry.get("resource_id") or "").strip():
            row["resource"] = str(entry["resource_id"])
    return row


def stt_providers() -> list[dict]:
    """中台能用的语音识别提供商，四家内建 + AstrBot 里额外的那些。

    **不依赖 AstrBot**：四家（小米 / 豆包 / 腾讯 / 讯飞）永远在列表里，密钥先在设置页填；
    AstrBot 开着时，没填的那段密钥从它那份配置里读（插件设置页 / 提供商条目），
    并把 AstrBot 里多出来的 STT（比如 glm-asr）一起列出来走 OpenAI 兼容。

    key 不是列出它的条件：以前要求「条目上有 api_key」才列，用户在 AstrBot 面板点一次保存
    （面板按自己的 schema 重写条目、抹掉手填的 api_key），下拉四项全消失、识别器也建不起来
    （2026-11-10 现场）。缺 key 是使用时的报错，不该让选项消失。
    """
    cfg = read_config()
    astro: dict[str, dict] = {}
    for entry in _entries(cfg):
        if str(entry.get("provider_type") or "") != "speech_to_text":
            continue
        if entry.get("enable") is False:
            continue
        astro[str(entry.get("id") or "")] = entry

    out: list[dict] = []
    used: set[str] = set()
    for definition in BUILTIN_STT:
        entry = astro.get(definition["id"])
        row = _builtin_row(definition, entry)
        if not (row["base"] or row["type"]):
            continue
        out.append(row)
        used.add(definition["id"])

    # AstrBot 里还多出来的 STT（不在四家里）：照样列出来，走 OpenAI 兼容那套
    for provider_id, entry in astro.items():
        if provider_id in used:
            continue
        base = str(entry.get("api_base") or "").rstrip("/")
        row = {"id": provider_id, "type": str(entry.get("type") or ""),
               "model": str(entry.get("model") or entry.get("type") or provider_id),
               "base": base, "resource": str(entry.get("resource_id") or ""),
               "key": str(entry.get("api_key") or "").strip() or _plugin_cred("doubao_api_key"),
               "key2": "", "key3": "", "source": "AstrBot"}
        out.append(row)
    return out


def manual_text_conn() -> dict:
    """设置页自填的文字聊天连接：地址 / key / 模型名三项全填才算数。

    为什么要这个：AstrBot 不在的时候，语音直连和主动聊天也得能出话。三项只填一两项
    多半是还没填完，这时宁可退回 AstrBot 的提供商，也不要拿半套配置去请求。
    """
    base = _setting_text("llm.base_url").rstrip("/")
    key = _setting_text("llm.api_key")
    model = _setting_text("llm.model")
    if base and key and model:
        return {"id": "自定义", "base": base, "key": key, "model": model}
    return {}


def current_chat_provider_id() -> str:
    """AstrBot 当前默认的文字聊天提供商 id（agent_runner 里那个）。"""
    cfg = read_config()
    runner = cfg.get("agent_runner") or {}
    model = ((runner.get("config") or {}).get("model") or {})
    return str(model.get("provider_id") or "").strip()


def chat_conn(provider_id: str = "") -> dict:
    """显式选择提供商；custom 才读手填连接，空值跟随 AstrBot 当前默认。"""
    provider_id = str(provider_id or "").strip()
    if provider_id == "custom":
        return manual_text_conn()
    wanted = provider_id or current_chat_provider_id()
    row = conn(wanted, "chat") if wanted else {}
    if row.get("base") and row.get("key"):
        return row
    if provider_id:
        return {}
    for candidate in providers("chat"):
        if candidate.get("base") and candidate.get("key"):
            return candidate
    return {}


def balance_supported() -> tuple[bool, str]:
    """余额能不能算：只有当前文字聊天模型走 DeepSeek 才算。

    余额查的是 DeepSeek 官方接口（user/balance），别家没有这个接口；把 DeepSeek 的
    余额显示成别家模型的余额会误导，所以这里直接说不支持，别硬凑一个数字。
    返回 (能不能算, 提示文案)。
    """
    try:
        chosen = _setting_text("llm.chat_provider")
        conn = chat_conn(chosen)
    except Exception:  # noqa: BLE001 - 读不到配置就按不支持处理，别显示错的余额
        return False, "读不到聊天模型配置，暂时不显示余额"
    if not conn:
        return True, ""      # 没配自填、也没读到 AstrBot：沿用原来的行为
    text = " ".join(str(conn.get(key) or "") for key in ("id", "base", "model")).lower()
    if "deepseek" in text:
        return True, ""
    name = str(conn.get("model") or conn.get("id") or "当前模型")
    return False, f"当前模型（{name}）不支持余额计算，余额只支持 DeepSeek"


def stt_choices() -> list[tuple[str, str]]:
    """给设置页下拉用的 [(值, 显示文本)]。

    第一项是「中台默认（小米）」——中台自带四家，**不依赖 AstrBot**；AstrBot 开着时
    它的 STT 也并进列表（标签不带「中台直连」），选哪个就用哪个。
    """
    rows = [("", "中台默认（小米）")]
    for row in stt_providers():
        label = row["model"] or row["id"]
        if row.get("source") == "中台内置":
            label = f"{label}（中台直连）"
        rows.append((row["id"], label))
    return rows


#: 启动时读一次 AstrBot 的模型清单，之后整个进程不再重读：
#: 用户要求「只在应用启动时同步一遍，其他任何时候不同步」。
_STARTUP = {"chat": None, "vision": None, "asr": None}


def startup_choices(kind: str = "chat") -> list[tuple[str, str]]:
    """应用启动时调用一次：把 AstrBot 支持的模型列出来并缓存，后续直接用缓存。"""
    kind = "asr" if kind == "asr" else ("vision" if kind == "vision" else "chat")
    if _STARTUP[kind] is None:
        if kind == "asr":
            _STARTUP[kind] = stt_choices()
        else:
            rows = [("", "跟 AstrBot 当前默认")]
            if kind == "chat":
                rows.append(("custom", "自定义连接"))
            for row in providers(kind):
                rows.append((row["id"], _short_label(row)))
            _STARTUP[kind] = rows
    return _STARTUP[kind]


def stt_conn(provider_id: str = "") -> dict:
    """按 id 取语音识别提供商；留空取第一个。"""
    rows = stt_providers()
    provider_id = str(provider_id or "").strip()
    if not provider_id:
        return rows[0] if rows else {}
    for row in rows:
        if row["id"] == provider_id:
            return row
    return {}
