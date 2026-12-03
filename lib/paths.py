"""外部路径的唯一入口：读设置里的 path.*。

2026-11-07：以前 console_state / watchdog / start_services / console_helpers 各写一份
读取逻辑，console_state 干脆写死 7 个常量——结果就是「设置里改了路径，控制台还用旧的」。
以后所有外部路径都从这里拿，别再各写一份。

2026-11-10（1.1.94）：**不再有本机绝对路径兜底**。以前没设置就退回
`C:\\GPT-SoVITS`、`D:\\some\\path\\...` 这些本机路径，包搬到别人电脑上会拿着不存在的路径
硬起服务，报出来的错还是「系统找不到指定的文件」。现在没设置就是空串，由调用方
显示「未设置」并提示去「设置 → 依赖路径」，不认识这台机就不要假装认识。
"""
from __future__ import annotations

#: 只有「本来就不该有默认值」的几项留在这里；外部程序的安装路径一律留空，
#: 由用户在「设置 → 依赖路径」里指，指完存进 data/settings.json。
DEFAULTS: dict[str, str] = {
    "asr_model": "",
    "douyin_vendor": "",
    "astrbot_root": "",
}


def get(name: str) -> str:
    """读一项路径：设置里有值就用它，没有就是空串（表示这台机没装/没指）。"""
    try:
        from lib import settings

        value = str(settings.get("path." + name) or "").strip()
    except Exception:  # noqa: BLE001 - 设置读不到按没设置处理
        value = ""
    return value or DEFAULTS.get(name, "")


def is_set(name: str) -> bool:
    """这项路径指过了吗（空串=没指）。"""
    return bool(get(name))


