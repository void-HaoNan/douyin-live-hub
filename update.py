"""更新：检查 GitHub 上的新版本，按「只换代码、不动数据」的规则应用更新包。

用法（命令行）：
  python update.py check                 只看有没有新版本（GitHub 404 会自动退回 git 比对）
  python update.py check --git           只用 git 比 VERSION
  python update.py verify --zip 包路径    校验更新包（清单 + 每个文件哈希）
  python update.py apply --remote         从 GitHub 下载最新 release 更新
  python update.py apply --git            直接 git pull --ff-only

规则：
- 只覆盖代码文件（.py / .md / VERSION 等），跳过 data/、models/、_vendor/、assets/、
  __pycache__、.git、tests/shots 这些运行数据或第三方目录
- 覆盖前把被替换的代码备份到 backups/update-时间戳/
- 更新完打印新版本，并提示重启服务
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lib import version

REPO = "void-HaoNan/douyin-live-hub"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
SKIP_DIRS = {"data", "models", "_vendor", "assets", "__pycache__", ".git", "backups",
             "_work", ".ruff_cache", "tests/shots", "tests/logs"}
SKIP_EXT = {".pyc", ".log", ".jsonl", ".db", ".wav", ".mp3", ".png", ".jpg", ".zip"}


def _skip(rel_path: str) -> bool:
    parts = rel_path.replace("\\", "/").split("/")
    if any(part in SKIP_DIRS for part in parts):
        return True
    return rel_path.lower().endswith(tuple(SKIP_EXT))


def _get_json(url: str, timeout: float):
    request = urllib.request.Request(url, headers={"User-Agent": "douyin-live-updater"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", "ignore"))



def _git(*args, timeout: float = 30.0):
    """跑一条 git 命令，返回 (成功, 输出)。不走环境里的 HTTP 代理。"""
    env = {key: value for key, value in os.environ.items()
           if key.upper() not in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")}
    command = ["git", "-c", "http.proxy=", "-c", "https.proxy=", *args]
    try:
        result = subprocess.run(command, cwd=HERE, capture_output=True,
                                text=True, encoding="utf-8", errors="replace",
                                timeout=timeout, check=False, env=env)
        return result.returncode == 0, (result.stdout or result.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as error:
        return False, str(error)[:120]


def check_git(timeout: float = 30.0) -> dict:
    """私有仓库场景：用 git 比较本地和远端的 VERSION。"""
    local = version.version()
    ok, branch_out = _git("rev-parse", "--abbrev-ref", "HEAD")
    branch = branch_out.strip() or "master"
    ok, out = _git("fetch", "--quiet", "origin", timeout=timeout)
    if not ok:
        return {"ok": False, "local": local, "source": "git",
                "error": "拉取远端失败：" + out.replace("\n", " ")[:120]}
    ok, remote_version = _git("show", f"origin/{branch}:VERSION")
    if not ok or not remote_version:
        return {"ok": False, "local": local, "source": "git",
                "error": "远端没有 VERSION 文件"}
    return {"ok": True, "local": local, "latest": remote_version.strip().splitlines()[0],
            "source": "git", "branch": branch}


def apply_git(timeout: float = 60.0) -> dict:
    """git 拉取更新：只动代码，data/ 和模型目录都在忽略名单里。"""
    info = check_git(timeout)
    if not info.get("ok"):
        return info
    if not _newer(info["local"], info["latest"]):
        return {"ok": True, "updated": False, "local": info["local"],
                "message": "已经是最新版本"}
    branch = info.get("branch") or "master"
    ok, out = _git("pull", "--ff-only", "origin", branch, timeout=timeout)
    if not ok:
        return {"ok": False, "error": "拉取失败：" + out.replace("\n", " ")[:160]}
    return {"ok": True, "updated": True, "before": info["local"],
            "now": version.version(), "output": out[-200:]}


def check_remote(timeout: float = 12.0) -> dict:
    """问一下 GitHub 最新版本：优先 release，其次 tag；都没有就说明原因。"""
    local = version.version()
    try:
        data = _get_json(API, timeout)
        latest = str(data.get("tag_name") or "").lstrip("v")
        assets = [item.get("browser_download_url") for item in data.get("assets") or []]
        return {"ok": True, "local": local, "latest": latest,
                "url": assets[0] if assets else "", "notes": data.get("body") or "",
                "source": "release"}
    except Exception as error:  # noqa: BLE001 - release 没有就试 tag
        first_error = str(error)[:120]
    try:
        tags = _get_json(f"https://api.github.com/repos/{REPO}/tags", timeout)
        if isinstance(tags, list) and tags:
            latest = str(tags[0].get("name") or "").lstrip("v")
            zip_url = f"https://github.com/{REPO}/archive/refs/tags/v{latest}.zip"
            return {"ok": True, "local": local, "latest": latest, "url": zip_url,
                    "notes": "来自 tag", "source": "tag"}
        return {"ok": True, "local": local, "latest": local, "url": "",
                "notes": "仓库还没有发布版本或 tag", "source": "none"}
    except Exception as error:  # noqa: BLE001 - 网络不通
        return {"ok": False, "local": local,
                "error": f"{first_error} / {str(error)[:80]}"}


def check(fetch_remote=None, fetch_git=None) -> dict:
    """检查更新：先问 GitHub，问不到就退回 git 比对。

    为什么要有退路：私有仓库的 releases API 不带 token 会返回 404，
    而 `git fetch` 吃的是本机已配好的凭据，照样能比 VERSION（2026-11-08 实测）。
    """
    remote = (fetch_remote or check_remote)()
    if remote.get("ok"):
        return remote
    fallback = (fetch_git or check_git)()
    if fallback.get("ok"):
        fallback["note"] = "GitHub API 不可用（私有仓库没 token 或没发 release），已改用 git 比对"
        fallback["remote_error"] = str(remote.get("error") or "")[:160]
        return fallback
    return remote


def _newer(local: str, latest: str) -> bool:
    def parts(value: str) -> list:
        out = []
        for piece in str(value).split("."):
            digits = "".join(ch for ch in piece if ch.isdigit())
            out.append(int(digits) if digits else 0)
        return out

    return parts(latest) > parts(local)


MANIFEST_NAME = "update_manifest.json"


def _sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def _file_sha256(path: str) -> str:
    with open(path, "rb") as handle:
        return _sha256(handle.read())


def read_manifest(zip_path: str) -> dict:
    """读更新包里的清单；没有清单返回空字典（旧格式包）。"""
    try:
        with zipfile.ZipFile(zip_path) as archive:
            names = archive.namelist()
            if MANIFEST_NAME not in names:
                return {}
            return json.loads(archive.read(MANIFEST_NAME).decode("utf-8"))
    except Exception:  # noqa: BLE001 - 坏包由调用方报错
        return {}


def verify_package(zip_path: str) -> dict:
    """校验更新包：清单存在、文件齐全、每个文件 sha256 对得上。"""
    if not os.path.isfile(zip_path):
        return {"ok": False, "error": "包不存在"}
    manifest = read_manifest(zip_path)
    if not manifest:
        return {"ok": True, "legacy": True, "version": "", "notes": "",
                "package_sha256": _file_sha256(zip_path)}
    files = manifest.get("files") or {}
    missing, bad = [], []
    with zipfile.ZipFile(zip_path) as archive:
        names = set(archive.namelist())
        for rel, meta in files.items():
            if rel not in names:
                missing.append(rel)
                continue
            if meta.get("sha256") and _sha256(archive.read(rel)) != meta["sha256"]:
                bad.append(rel)
    if missing or bad:
        return {"ok": False,
                "error": f"更新包校验失败：缺 {len(missing)} 个文件、{len(bad)} 个哈希不符",
                "missing": missing[:5], "bad": bad[:5]}
    return {"ok": True, "legacy": False,
            "version": str(manifest.get("version") or ""),
            "min_version": str(manifest.get("min_version") or ""),
            "notes": str(manifest.get("notes") or ""),
            "files": files,
            "package_sha256": _file_sha256(zip_path)}


def _copy_tree(src: str, dst: str) -> int:
    count = 0
    for root, _dirs, names in os.walk(src):
        for name in names:
            source = os.path.join(root, name)
            rel = os.path.relpath(source, src)
            target = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(source, target)
            count += 1
    return count


def _added_list_path(backup_dir: str) -> str:
    """新增文件清单的存放位置。

    放在备份目录**旁边**而不是里面：否则 _copy_tree 会把清单本身也还原到
    程序根目录，回滚完盘上多一个 _added.json。
    """
    return backup_dir.rstrip("\\/") + ".added.json"


def _restore(backup_dir: str) -> int:
    """把备份目录里的文件复制回去，并删掉本次更新新增的文件。"""
    if not backup_dir or not os.path.isdir(backup_dir):
        return 0
    restored = _copy_tree(backup_dir, HERE)
    # 2026-11-12：以前只还原「被覆盖过」的文件，更新里新增的文件永远留在盘上，
    # 回滚后等于半个新版本。这里按应用时记下的清单删掉它们。
    added_path = _added_list_path(backup_dir)
    try:
        with open(added_path, "r", encoding="utf-8-sig") as handle:
            added = json.load(handle) or []
    except (OSError, ValueError):
        return restored
    for rel in added:
        target = os.path.join(HERE, rel)
        try:
            if os.path.isfile(target):
                os.remove(target)
                restored += 1
        except OSError:
            continue
    # 顺手清掉因此变空的目录（只在程序目录以内，删不掉就留着）
    for rel in added:
        folder = os.path.dirname(os.path.join(HERE, rel))
        while folder and os.path.abspath(folder) != os.path.abspath(HERE):
            try:
                os.rmdir(folder)
            except OSError:
                break
            folder = os.path.dirname(folder)
    return restored


def latest_backup() -> str:
    root = os.path.join(HERE, "backups")
    if not os.path.isdir(root):
        return ""
    items = [os.path.join(root, name) for name in os.listdir(root)
             if name.startswith("update-") and os.path.isdir(os.path.join(root, name))]
    return max(items) if items else ""


def rollback(backup_dir: str = "") -> dict:
    """回滚到上一次更新前的文件（默认最近一次备份）。"""
    target = backup_dir or latest_backup()
    if not target or not os.path.isdir(target):
        return {"ok": False, "error": "没有可回滚的备份"}
    count = _restore(target)
    return {"ok": True, "restored": count, "backup": target,
            "now": version.version()}


def apply_zip(zip_path: str, backup: bool = True, force: bool = False) -> dict:
    """应用更新包：校验 → 版本检查 → 暂存 → 备份 → 增量覆盖 → 结果核对。"""
    if not os.path.isfile(zip_path):
        return {"ok": False, "error": "包不存在"}
    info = verify_package(zip_path)
    if not info.get("ok"):
        return info
    local = version.version()
    stamp = time.strftime("%Y%m%d-%H%M%S")

    if info.get("legacy"):
        # 旧格式包：没有清单，按原样整体覆盖（仍然备份）
        backup_dir = os.path.join(HERE, "backups", "update-" + stamp)
        replaced, skipped = [], 0
        with zipfile.ZipFile(zip_path) as archive:
            names = archive.namelist()
            roots = {name.split("/")[0] for name in names if "/" in name}
            prefix = (roots.pop() + "/") if len(roots) == 1 and all(
                name.startswith(roots.copy().pop() + "/") for name in names) else ""
            for name in names:
                if name.endswith("/"):
                    continue
                rel = name[len(prefix):] if prefix and name.startswith(prefix) else name
                if not rel or _skip(rel):
                    skipped += 1
                    continue
                target = os.path.join(HERE, rel)
                if backup and os.path.isfile(target):
                    keep = os.path.join(backup_dir, rel)
                    os.makedirs(os.path.dirname(keep), exist_ok=True)
                    shutil.copy2(target, keep)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with archive.open(name) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                replaced.append(rel)
        return {"ok": True, "legacy": True, "replaced": len(replaced), "skipped": skipped,
                "backup": backup_dir if backup else "", "now": version.version()}

    target_version = str(info.get("version") or "")
    if target_version and not force and not _newer(local, target_version):
        return {"ok": False, "local": local, "error": f"当前已经是 {local}，无需更新到 {target_version}"}
    min_version = str(info.get("min_version") or "")
    # _newer(a, b) 的语义是「b 比 a 新」：这里要判断 min_version 比 local 新
    if min_version and _newer(local, min_version):
        return {"ok": False, "local": local,
                "error": f"这个更新包要求先升到 {min_version}，当前 {local} 版本太旧，请用完整交付包"}

    # 1) 解到暂存区
    stage = os.path.join(HERE, "backups", "staging-" + stamp)
    os.makedirs(stage, exist_ok=True)
    wanted = [rel for rel in (info.get("files") or {}) if not _skip(rel)]
    with zipfile.ZipFile(zip_path) as archive:
        for rel in wanted:
            target = os.path.join(stage, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with archive.open(rel) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)

    # 2) 只挑有变化的文件（增量）
    changed = []
    for rel in wanted:
        source = os.path.join(stage, rel)
        target = os.path.join(HERE, rel)
        same = (os.path.isfile(target)
                and _file_sha256(source) == _file_sha256(target))
        if not same:
            changed.append(rel)

    # 3) 备份要覆盖的文件，并记下「更新前不存在」的那些（回滚时要删掉）
    backup_dir = os.path.join(HERE, "backups", "update-" + stamp)
    if backup:
        added = []
        for rel in changed:
            target = os.path.join(HERE, rel)
            if os.path.isfile(target):
                keep = os.path.join(backup_dir, rel)
                os.makedirs(os.path.dirname(keep), exist_ok=True)
                shutil.copy2(target, keep)
            else:
                added.append(rel)
        try:
            with open(_added_list_path(backup_dir), "w", encoding="utf-8") as handle:
                json.dump(added, handle, ensure_ascii=False)
        except OSError:
            pass

    # 4) 覆盖 + 逐项核对
    try:
        for rel in changed:
            source = os.path.join(stage, rel)
            target = os.path.join(HERE, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(source, target)
        if target_version:
            now = version.version()
            if now != target_version:
                raise RuntimeError(f"应用后版本是 {now}，期望 {target_version}")
    except Exception as error:  # noqa: BLE001 - 失败必须回滚，不能留半个新版本
        restored = _restore(backup_dir)
        return {"ok": False, "error": f"应用失败，已回滚 {restored} 个文件：{str(error)[:100]}",
                "backup": backup_dir}

    shutil.rmtree(stage, ignore_errors=True)
    state = os.path.join(HERE, "backups", "update_state.json")
    try:
        with open(state, "w", encoding="utf-8") as handle:
            json.dump({"from": local, "to": target_version, "at": time.time(),
                       "backup": backup_dir, "files": len(changed)}, handle, ensure_ascii=False)
    except OSError:
        pass
    return {"ok": True, "updated": True, "from": local, "now": version.version(),
            "replaced": len(changed), "skipped": len(wanted) - len(changed),
            "backup": backup_dir, "package_sha256": info.get("package_sha256", "")}


def apply_remote() -> dict:
    info = check_remote()
    if not info.get("ok"):
        return info
    if not _newer(info["local"], info["latest"]):
        return {"ok": True, "updated": False, "local": info["local"],
                "message": "已经是最新版本"}
    url = info.get("url")
    if not url:
        return {"ok": False, "error": "最新 release 没有可下载的包"}
    tmp = os.path.join(HERE, "backups", "download-" + os.path.basename(url))
    os.makedirs(os.path.dirname(tmp), exist_ok=True)
    with urllib.request.urlopen(url, timeout=60) as response, open(tmp, "wb") as handle:
        shutil.copyfileobj(response, handle)
    result = apply_zip(tmp)
    result["updated"] = True
    result["latest"] = info["latest"]
    return result


def local_packages() -> list:
    """包目录里有没有人工放好的更新包（离线用户的可选通道）。"""
    out = []
    for name in ("update.zip", "更新包.zip"):
        path = os.path.join(HERE, name)
        if os.path.isfile(path):
            out.append(path)
    updates = os.path.join(HERE, "updates")
    if os.path.isdir(updates):
        for name in sorted(os.listdir(updates)):
            if name.lower().endswith(".zip"):
                out.append(os.path.join(updates, name))
    return out


def check_local() -> dict:
    """读本地更新包里的 VERSION，跟当前版本比。"""
    local = version.version()
    packages = local_packages()
    if not packages:
        return {"ok": False, "source": "local", "local": local,
                "error": "没有本地更新包"}
    path = packages[-1]
    try:
        with zipfile.ZipFile(path) as archive:
            names = [n for n in archive.namelist() if n.rstrip("/").endswith("VERSION")]
            if not names:
                return {"ok": False, "source": "local", "local": local,
                        "error": "更新包里没有 VERSION"}
            latest = archive.read(names[0]).decode("utf-8-sig").strip().splitlines()[0]
    except Exception as error:  # noqa: BLE001 - 坏包要说清原因
        return {"ok": False, "source": "local", "local": local,
                "error": f"读更新包失败：{str(error)[:80]}"}
    return {"ok": True, "source": "local", "local": local, "latest": latest,
            "url": path, "notes": "来自包目录里的更新包"}


def check_auto() -> dict:
    """按「git → 本地更新包 → GitHub」的顺序探测，交付包用户不装 git 也能更新。"""
    for probe in (check_git, check_local, check_remote):
        try:
            info = probe()
        except Exception:  # noqa: BLE001, S112 - 某条通道挂了就试下一条
            continue
        if info.get("ok"):
            return info
    return {"ok": False, "local": version.version(),
            "error": "没找到更新包：把 update.zip 放到程序目录（或 updates 文件夹）再试"}


def apply_auto(timeout: float = 90.0) -> dict:
    """自动更新：git 优先，其次本地更新包，最后 GitHub release。"""
    info = check_auto()
    if not info.get("ok"):
        return info
    local = str(info.get("local") or version.version())
    latest = str(info.get("latest") or "")
    if not latest or not _newer(local, latest):
        return {"ok": True, "updated": False, "local": local,
                "message": "已经是最新版本"}
    source = str(info.get("source") or "")
    if source == "git":
        return apply_git(timeout)
    if source == "local":
        result = apply_zip(str(info.get("url")))
        result["updated"] = True
        result["latest"] = latest
        return result
    return apply_remote()


def main(argv: list) -> int:
    action = argv[1] if len(argv) > 1 else "check"
    if action == "check":
        if "--git" in argv:
            print(json.dumps(check_git(), ensure_ascii=False, indent=2))
            return 0
        # 默认先问 GitHub，404 就自动退回 git 比对（私有仓库常见）
        print(json.dumps(check(), ensure_ascii=False, indent=2))
        return 0
    if action == "apply":
        if "--git" in argv:
            print(json.dumps(apply_git(), ensure_ascii=False, indent=2))
            return 0
        if "--remote" in argv:
            print(json.dumps(apply_remote(), ensure_ascii=False, indent=2))
            return 0
        if "--zip" in argv:
            path = argv[argv.index("--zip") + 1]
            print(json.dumps(apply_zip(path, force="--force" in argv), ensure_ascii=False, indent=2))
            return 0
    if action == "verify" and "--zip" in argv:
        path = argv[argv.index("--zip") + 1]
        print(json.dumps(verify_package(path), ensure_ascii=False, indent=2))
        return 0
    if action == "rollback":
        backup = argv[argv.index("--backup") + 1] if "--backup" in argv else ""
        print(json.dumps(rollback(backup), ensure_ascii=False, indent=2))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
