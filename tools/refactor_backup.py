from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path


CRITICAL_NAMES = {
    "settings.json", "queue_state.json", "affinity.json", "gift_credits.json",
    "gift_accum.json", "theme.json", "config.json", "live_state.db",
}
AUDIT_EXCLUDES = {
    ".git", "__pycache__", "runtime", "third_party", "_vendor", "_deps",
    "assets", "models", "data", "backups", "vendor", "build", "dist",
}


def backup_destination(path) -> bool:
    target = Path(path)
    if target.exists():
        return False
    target.mkdir(parents=True)
    return True


def _sha256(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def manifest_row(path, root=None) -> dict:
    source = Path(path)
    name = source.name if root is None else source.relative_to(root).as_posix()
    return {"path": name, "size": source.stat().st_size, "sha256": _sha256(source)}


def _stable_copy(source, destination, attempts=20) -> None:
    source, destination = Path(source), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(attempts):
        before = _sha256(source)
        shutil.copyfile(source, destination)
        after = _sha256(source)
        if before == after == _sha256(destination):
            return
        time.sleep(0.1)
    raise RuntimeError(f"文件持续变化，无法取得一致快照：{source.name}")


def _copy_file(source, destination) -> None:
    if Path(source).name in CRITICAL_NAMES:
        _stable_copy(source, destination)
        return
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)


def _audit_files(roots) -> list[tuple[Path, list[str]]]:
    rows = []
    for root in roots:
        root = Path(root)
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.py")):
            relative = path.relative_to(root)
            if AUDIT_EXCLUDES.intersection(relative.parts) or path.stat().st_size > 2_000_000:
                continue
            try:
                lines = path.read_text(encoding="utf-8-sig").splitlines()
            except (OSError, UnicodeError):
                continue
            rows.append((path, lines))
    return rows


def _setting_keys(roots) -> list[str]:
    for root in roots:
        candidate = Path(root) / "lib" / "settings.py"
        if not candidate.is_file():
            continue
        text = candidate.read_text(encoding="utf-8-sig")
        return sorted(set(re.findall(r'^\s{4}"([a-z][\w]*\.[\w]+)": \{', text, re.M)))
    return []


def build_audit(roots) -> dict:
    files = _audit_files(roots)
    songs, gifts, media = [], [], []
    for path, lines in files:
        for number, line in enumerate(lines, 1):
            location = f"{path.as_posix()}:{number}"
            if any(word in line for word in ("点歌", "唱歌", "翻唱", "/song/request",
                                               "queue.submit", "song_intent", "handle_song_request")):
                songs.append({"at": location, "text": line.strip()[:240]})
            if any(word in line for word in ("gift", "GIFT", "礼物", "affinity.record")):
                gifts.append({"at": location, "text": line.strip()[:240]})
            if any(word in line for word in ("queue_item", "resolved_id", "/art", "song_cache",
                                               "PLAYER", "lyric", "cover")):
                media.append({"at": location, "text": line.strip()[:240]})
    settings = []
    for key in _setting_keys(roots):
        consumers = []
        for path, lines in files:
            if path.name == "settings.py":
                continue
            for number, line in enumerate(lines, 1):
                if key in line:
                    consumers.append(f"{path.as_posix()}:{number}")
        settings.append({"key": key, "consumers": consumers})
    return {"song_commands": songs, "gift_flow": gifts,
            "settings": settings, "media_flow": media}


def run_backup(output, sources: dict) -> dict:
    output = Path(output)
    if output.exists():
        raise FileExistsError(f"回滚目录已存在：{output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.parent / f".{output.name}.partial-{uuid.uuid4().hex}"
    if not backup_destination(partial):
        raise FileExistsError(f"临时回滚目录已存在：{partial}")
    try:
        for name, source in sources.items():
            source = Path(source)
            if not source.is_dir():
                raise FileNotFoundError(f"备份来源不存在：{source}")
            shutil.copytree(source, partial / name, copy_function=_copy_file)
        rows = [manifest_row(path, partial) for path in sorted(partial.rglob("*"))
                if path.is_file() and path.name not in ("manifest.json", "audit.json")]
        audit = build_audit([partial / name for name in sources if name != "runtime"])
        (partial / "audit.json").write_text(
            json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
        manifest = {"created_at": time.time(), "sources": sorted(sources), "files": rows}
        (partial / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(partial, output)
        return {"output": str(output), "files": len(rows), "audit": audit}
    except Exception:
        shutil.rmtree(partial, ignore_errors=True)
        raise


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--source")
    parser.add_argument("--runtime")
    parser.add_argument("--plugin")
    parser.add_argument("--plugin-source")
    args = parser.parse_args()
    data_dir = os.environ.get("PYMSS_DATA_DIR", "")
    source = args.source or Path(__file__).resolve().parents[1]
    runtime = args.runtime or os.environ.get("PYMSS_RUNTIME_DIR", "")
    if not runtime and data_dir:
        runtime = str(Path(data_dir).parent)
    plugin = args.plugin or os.environ.get("DOUYIN_PLUGIN_DIR", "")
    plugin_source = args.plugin_source or os.environ.get("DOUYIN_PLUGIN_SOURCE_DIR", "")
    missing = [name for name, value in (("runtime", runtime), ("plugin", plugin),
                                        ("plugin-source", plugin_source)) if not value]
    if missing:
        raise ValueError("缺少备份来源，请用参数或环境变量指定：" + ", ".join(missing))
    result = run_backup(args.output, {
        "source": source,
        "runtime": runtime,
        "plugin": plugin,
        "plugin-source": plugin_source,
    })
    print(json.dumps({"output": result["output"], "files": result["files"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
