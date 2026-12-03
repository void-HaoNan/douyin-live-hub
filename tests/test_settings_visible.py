"""每个需要用户配置的键都必须在统一设置目录里有入口。"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lib import settings, settings_catalog

INTERNAL_KEYS = {"desktop.app_path", "account.netease_cookie"}


def main() -> int:
    required = {key for key, spec in settings.SCHEMA.items()
                if str(spec.get("location") or "") == "dialog" and key not in INTERNAL_KEYS}
    shown = set(settings_catalog.visible_keys())
    missing = sorted(required - shown)
    if missing:
        print(f"✗ 有 {len(missing)} 个设置项没有界面入口：")
        for key in missing:
            print("  -", key, "→", settings.SCHEMA[key].get("label"))
        return 1
    print(f"✓ {len(required)} 个需要配置的设置项都有界面入口")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
