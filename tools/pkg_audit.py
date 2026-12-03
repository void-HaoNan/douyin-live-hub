"""交付包体检：包里的代码是否和仓库一致（打包前/手工同步后都该跑一遍）。

清单来源是 build_portable.py 自己用的 `lib.pack_manifest.service_files()`，
不是手写列表——避免「我以为是这些」和实际打包清单不一致。

用法：
    python tools/pkg_audit.py                 # 只体检
    python tools/pkg_audit.py --apply         # 把仓库里更新的文件同步进交付包，并清 __pycache__
    python tools/pkg_audit.py --pkg D:\\某目录  # 指定交付包位置（默认当前工作目录下的 dist-portable）
"""
from __future__ import annotations

import hashlib
import os
import pathlib
import py_compile
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_PKG = pathlib.Path(os.environ.get("PYMSS_PKG", ""))  # 用 --pkg 或环境变量指定
#: 包内多余但正常的文件（构建工具不进包、启动器由打包脚本单独拷）
IGNORE_EXTRA = {"build.py", "launcher.py"}
sys.path.insert(0, str(ROOT))


def digest(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    args = sys.argv[1:]
    apply = "--apply" in args
    pkg = DEFAULT_PKG
    if "--pkg" in args:
        pkg = pathlib.Path(args[args.index("--pkg") + 1])

    from lib.pack_manifest import service_files

    wanted = service_files(str(ROOT))
    same, stale, missing = [], [], []
    for rel in wanted:
        src, dst = ROOT / rel, pkg / rel
        if not dst.is_file():
            missing.append(rel)
        elif digest(src) != digest(dst):
            stale.append(rel)
        else:
            same.append(rel)

    extra = []
    for path in pkg.rglob("*.py"):
        rel = str(path.relative_to(pkg)).replace("\\", "/")
        if rel.startswith(("runtime/", "_vendor/")) or "__pycache__/" in rel:
            continue
        if rel not in set(wanted) and rel not in IGNORE_EXTRA:
            extra.append(rel)

    print(f"打包清单 {len(wanted)} 项：一致 {len(same)}，包内旧了 {len(stale)}，缺失 {len(missing)}")
    for rel in stale:
        print(f"  - 旧：{rel}")
    for rel in missing:
        print(f"  - 缺：{rel}")
    for rel in sorted(extra):
        print(f"  + 多：{rel}")
    if not apply:
        print("\n只体检（加 --apply 才同步）")
        return 0
    if not stale and not missing:
        print("\n没有需要同步的文件")
        return 0
    for rel in stale + missing:
        dst = pkg / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, dst)
        if rel.endswith(".py"):
            py_compile.compile(str(dst), doraise=True, cfile=str(dst) + ".pyc-check")
            pathlib.Path(str(dst) + ".pyc-check").unlink(missing_ok=True)
            pyc = dst.parent / "__pycache__"
            if pyc.is_dir():
                for item in pyc.glob(dst.stem + ".*.pyc"):
                    item.unlink()
        print(f"✓ 同步 {rel}")
    print(f"\n同步完成：{len(stale) + len(missing)} 个文件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
