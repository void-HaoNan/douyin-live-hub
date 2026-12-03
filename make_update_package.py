"""生成带清单的离线更新包：dist-update/update-<版本>.zip。

清单 update_manifest.json 里记：版本、最低可升版本、每个文件的 sha256 和大小。
用户把它放进主包（根目录 update.zip 或 updates\\）后，控制台「立即更新」会：
校验清单 → 只替换有变化的文件 → 备份旧文件 → 失败自动回滚。

版本戳（version_stamp.json）从**主包**里取：它由 build_portable.py 按打包时的真实文件生成，
仓库里没有这份文件。以前这个脚本只收 VERSION，于是升级完运行目录的代码已经是新版、
版本戳还停在旧版，控制台一直提示「与版本戳不一致」（2026-11-13 实机踩到）。
现在还会拿戳逐个文件比对，源码改过但主包没重打就直接中止。
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import sys
import time
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
OUT_DIR = HERE.parent / "交付"
MANIFEST = "update_manifest.json"
SKIP_DIRS = ("runtime/", "_vendor/", "dist-", "backups/", "data/", "models/", "assets/", ".git/")

#: 主包产物目录（版本戳只在这里有）
PORTABLE = HERE.parent / "交付" / "大肥鱼直播控制台"


def collect() -> list[tuple[pathlib.Path, str]]:
    """返回 [(文件路径, 包内相对路径)]；版本戳优先取主包那份。

    不带 docs/：手册里写着更新包自己的 sha256，把手册打进包里就成了「包里那份的
    sha 永远比最新构建落后一版」的自指问题。手册跟着仓库走，不随升级分发。
    """
    items: list[tuple[pathlib.Path, str]] = []
    for path in list(HERE.glob("*.py")) + list((HERE / "lib").glob("*.py")):
        items.append((path, path.relative_to(HERE).as_posix()))
    
    for name in ("VERSION", "version_stamp.json"):
        local = HERE / name
        if local.is_file():
            items.append((local, name))
        elif name == "version_stamp.json" and (PORTABLE / name).is_file():
            items.append((PORTABLE / name, name))
    packaged = {
        path.relative_to(PORTABLE).as_posix()
        for path in list(PORTABLE.glob("*.py")) + list((PORTABLE / "lib").glob("*.py"))
    }
    return [(path, rel) for path, rel in items
            if path.is_file() and not rel.startswith(SKIP_DIRS)
            and (not rel.endswith(".py") or rel in packaged)]


def check_stamp(files: list[tuple[pathlib.Path, str]], version: str) -> list[tuple[pathlib.Path, str]]:
    """校验版本戳：必须有、版本要一致、逐个文件对得上。返回（可能补上戳的）文件列表。"""
    stamp_path = PORTABLE / "version_stamp.json"
    rels = {rel for _path, rel in files}
    if "version_stamp.json" not in rels:
        if stamp_path.is_file():
            files.append((stamp_path, "version_stamp.json"))
            rels.add("version_stamp.json")
        else:
            print("⚠ 没找到主包的 version_stamp.json（先跑 build_portable.py）：")
            print("  这次更新包不会带版本戳，用户升级后控制台会提示「与版本戳不一致」。")
            return files

    try:
        stamp = json.loads((PORTABLE / "version_stamp.json").read_text(encoding="utf-8"))
    except Exception as error:  # noqa: BLE001 - 戳坏了就按缺少处理
        print(f"⚠ 主包版本戳读不出来（{error}）：这次不带版本戳")
        files = [(p, r) for p, r in files if r != "version_stamp.json"]
        return files

    stamp_version = str(stamp.get("version") or "")
    if stamp_version != version:
        raise SystemExit(f"✗ 主包版本戳是 {stamp_version}，VERSION 是 {version}：先重打主包再打更新包")

    entries = stamp.get("files") or {}
    bad = []
    for path, rel in files:
        if rel == "version_stamp.json":
            continue
        want = entries.get(rel)
        if not want:
            continue
        got = hashlib.sha1(path.read_bytes()).hexdigest()[:12]
        if got != want:
            bad.append(rel)
    if bad:
        raise SystemExit("✗ 这些文件和主包版本戳对不上（源码改了但主包没重打）：" + "、".join(bad[:8]))
    print(f"版本戳：{stamp_version}，{len(entries)} 个文件，与本次要发的文件逐个对上")
    return files


def main() -> int:
    version = (HERE / "VERSION").read_text(encoding="utf-8-sig").strip()
    min_version = "1.4.0"
    marker = HERE / "UPDATE_MIN_VERSION"
    if marker.is_file():
        min_version = marker.read_text(encoding="utf-8-sig").strip() or min_version
    OUT_DIR.mkdir(exist_ok=True)
    target = OUT_DIR / f"update-{version}.zip"
    files = check_stamp(collect(), version)
    manifest = {"version": version, "min_version": min_version,
                "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "notes": "", "files": {}}
    for path, rel in files:
        data = path.read_bytes()
        manifest["files"][rel] = {"sha256": hashlib.sha256(data).hexdigest(),
                                  "size": len(data)}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, rel in files:
            archive.write(path, rel)
        archive.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
    package_sha = hashlib.sha256(target.read_bytes()).hexdigest()
    print(f"已生成 {target}（{len(files)} 个文件，{target.stat().st_size / 1024:.0f} KB，版本 {version}）")
    print(f"清单最低可升版本：{min_version}")
    print(f"整包 sha256：{package_sha}")
    print("发出去时把这个 sha256 一起给用户，他可以用 update.py verify --zip 核对")
    return 0


if __name__ == "__main__":
    sys.exit(main())
