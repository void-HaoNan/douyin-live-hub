"""`llm_pick.chat_conn("")` 必须能解析出 AstrBot 当前默认模型。

2026-11-14 真事故：设置里「跟 AstrBot 当前默认」存的是空 id，`conn("")` 在提供商
列表里匹配不到空 id，返回 {}，直连被判「没有 key」静默回退 AstrBot 全链——
默认配置写着走直连，实际一次都没走过。空 id 现在解析成 agent_runner 的 provider_id。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import llm_pick

failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        failures.append(f"{name}：{detail}" if detail else name)


def with_config(payload: dict):
    """把 llm_pick 读配置的路径临时指到一份假 cmd_config.json。"""
    tmpdir = tempfile.mkdtemp(prefix="llmpick_")
    path = os.path.join(tmpdir, "cmd_config.json")
    import json

    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
    original = llm_pick.config_path
    llm_pick.config_path = lambda: path
    return original


def restore(original) -> None:
    llm_pick.config_path = original


CFG = {
    "provider_sources": [
        {"id": "deepseek", "api_base": "https://api.deepseek.com/v1",
         "key": ["sk-test-deepseek"]},
        {"id": "zhipu", "api_base": "https://open.bigmodel.cn/api/paas/v4",
         "key": ["zp-test"]},
    ],
    "provider": [
        {"id": "zhipu/glm", "provider_source_id": "zhipu", "model": "glm-4",
         "modalities": ["text"]},
        {"id": "deepseek/deepseek-flash", "provider_source_id": "deepseek",
         "model": "deepseek-chat", "modalities": ["text"]},
    ],
    "agent_runner": {"config": {"model": {"provider_id": "deepseek/deepseek-flash"}}},
}


def main() -> int:
    original = with_config(CFG)
    real_manual = llm_pick.manual_text_conn
    llm_pick.manual_text_conn = lambda: {"id": "custom", "base": "https://custom.test",
                                          "key": "test", "model": "old-manual-model"}
    try:
        row = llm_pick.chat_conn("")
        check("空 id 能解析出连接", bool(row), str(row))
        check("解析到的是 AstrBot 当前默认", row.get("id") == "deepseek/deepseek-flash",
              str(row.get("id")))
        check("连接带 base", bool(row.get("base")), str(row))
        check("连接带 key", bool(row.get("key")))

        # 显式选择提供商优先；只有 custom 才使用手填连接。
        row2 = llm_pick.chat_conn("zhipu/glm")
        check("指定 id 不被旧手填值覆盖", row2.get("id") == "zhipu/glm", str(row2.get("id")))
        custom = llm_pick.chat_conn("custom")
        check("custom 才使用手填模型", custom.get("model") == "old-manual-model", str(custom.get("model")))
        check("显式无效提供商不偷偷换别家", llm_pick.chat_conn("missing/provider") == {})
        llm_pick._STARTUP["chat"] = None
        choices = dict(llm_pick.startup_choices("chat"))
        check("提供商清单有显式自定义入口", choices.get("custom") == "自定义连接", str(choices))

        # 默认 id 不在列表里 → 退第一个可用的
        broken = dict(CFG)
        broken["agent_runner"] = {"config": {"model": {"provider_id": "not/exist"}}}
        restore(original)
        original = with_config(broken)
        row3 = llm_pick.chat_conn("")
        check("默认 id 失效时退回第一个可用提供商", bool(row3), str(row3))

        # 配置为空 → 空结果（不能瞎编一个）
        restore(original)
        original = with_config({})
        check("配置为空时返回空", llm_pick.chat_conn("") == {})
    finally:
        restore(original)
        llm_pick.manual_text_conn = real_manual

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("llm_pick：空 id 解析默认提供商、失效退回、空配置返回空，全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
