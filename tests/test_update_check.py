"""检查更新的退路测试：GitHub 404 时要自动改用 git 比对，不能直接报错。

2026-11-08 实测：私有仓库没 token 时 releases/latest 和 tags 都是 404，
但 `git fetch` 用的是本机凭据，能拿到 origin/<branch>:VERSION。
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import update


def main() -> int:
    failures = []
    calls = []

    def remote_ok():
        calls.append("remote")
        return {"ok": True, "local": "1.1.37", "latest": "1.1.38", "source": "release"}

    def remote_404():
        calls.append("remote")
        return {"ok": False, "local": "1.1.37", "error": "HTTP Error 404: Not Found"}

    def git_ok():
        calls.append("git")
        return {"ok": True, "local": "1.1.37", "latest": "1.1.37", "source": "git"}

    def git_fail():
        calls.append("git")
        return {"ok": False, "error": "拉取远端失败：超时"}

    weird = update.check(fetch_remote=remote_ok, fetch_git=lambda: failures.append("不该走 git"))
    if not weird.get("ok") or weird.get("source") != "release":
        failures.append(f"GitHub 正常时不该退回 git：{weird}")
    if "git" in calls[:1]:
        failures.append("第一次调用不该先走 git")

    fallback = update.check(fetch_remote=remote_404, fetch_git=git_ok)
    if not fallback.get("ok") or fallback.get("source") != "git":
        failures.append(f"GitHub 404 应退回 git：{fallback}")
    if not fallback.get("note"):
        failures.append("退回 git 时要在 note 里说明原因")
    if "404" not in str(fallback.get("remote_error") or ""):
        failures.append(f"note 里应保留原始错误：{fallback.get('remote_error')}")

    both_fail = update.check(fetch_remote=remote_404, fetch_git=git_fail)
    if both_fail.get("ok"):
        failures.append("两条路都失败时不能报成功")
    if "404" not in str(both_fail.get("error") or ""):
        failures.append(f"两条路都失败时应保留 GitHub 的错误：{both_fail}")

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"检查更新退路测试：{len(failures)} 项失败")
        return 1
    print("检查更新退路测试：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
