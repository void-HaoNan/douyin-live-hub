"""版本信息：一个地方定版本，界面、接口、安装包都读它。

版本号写在仓库根的 VERSION 文件里（一行），也接受 lib/version.py 里的兜底值，
这样打包时只要改一个文件，代码里不再散落版本字符串。
"""
from __future__ import annotations

import os

from lib import apppaths

HERE = apppaths.app_dir()
VERSION_FILE = os.path.join(apppaths.res_dir(), "VERSION")
FALLBACK = "1.0.0"


def version() -> str:
    """读 VERSION 文件；读不到或格式不对就用兜底值。"""
    try:
        with open(VERSION_FILE, encoding="utf-8-sig") as handle:
            text = handle.read().strip().splitlines()[0].strip()
        if text:
            return text
    except (OSError, IndexError):
        pass
    return FALLBACK


def _commit_from_git_dir() -> str:
    """直接读 .git：pythonw 没有控制台时 subprocess 有时拿不到输出。"""
    git_dir = os.path.join(HERE, ".git")
    if not os.path.isdir(git_dir):
        return ""
    head_path = os.path.join(git_dir, "HEAD")
    try:
        with open(head_path, encoding="utf-8") as handle:
            head = handle.read().strip()
    except OSError:
        return ""
    if head.startswith("ref: "):
        ref_path = os.path.join(git_dir, head[5:].strip())
        try:
            with open(ref_path, encoding="utf-8") as handle:
                return handle.read().strip()[:7]
        except OSError:
            packed = os.path.join(git_dir, "packed-refs")
            try:
                with open(packed, encoding="utf-8") as handle:
                    for line in handle:
                        if line.endswith(head[5:].strip() + chr(10)):
                            return line.split()[0][:7]
            except OSError:
                return ""
    return head[:7] if len(head) >= 7 else ""


def commit() -> str:
    """当前代码的 git 短哈希；只读 .git，不跑 git。

    2026-11-07：以前读不到 .git 就 subprocess 跑 `git rev-parse`，
    每打开一次设置闪两个黑窗口，还要干等一两秒；绿色版本来就没有 .git，
    跑它纯属浪费，读不到就返回空。
    """
    return _commit_from_git_dir()


def info() -> dict:
    return {"version": version(), "commit": commit(), "root": HERE}
