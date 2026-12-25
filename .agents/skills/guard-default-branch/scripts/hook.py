# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""本庫的守衛：預設分支上不改動，先開分支走 pull request（見 CONTRIBUTING.md「從開發到上線」）。

依被編輯檔所在的工作樹判斷分支：宿主的工作目錄可能在主 checkout，與被編輯檔所在的 worktree 無關。
編輯前的檢查由 dispatch-skill-hooks 分派；
git pre-commit 以 `--adapter plain --files <工作樹根>` 直接呼叫。
"""

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "dispatch-skill-hooks" / "scripts"))

import _hook_runtime as hr


def git(directory: Path, *args: str) -> str | None:
    """在 `directory` 執行 git；失敗回傳 None。"""
    done = subprocess.run(
        ["git", "-C", str(directory), *args], capture_output=True, encoding="utf-8", check=False
    )
    return done.stdout.strip() if done.returncode == 0 else None


def protected_branch(path: Path) -> str | None:
    """`path` 所在的工作樹停在預設分支時回傳分支名。"""
    # 新檔的目錄可能還不存在：往上找最近存在的父目錄。
    directory = next((p for p in (path, *path.parents) if p.is_dir()), None)
    if directory is None or git(directory, "rev-parse", "--is-inside-work-tree") is None:
        return None
    remote_head = git(directory, "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD")
    default = remote_head.removeprefix("origin/") if remote_head else "main"
    return default if git(directory, "symbolic-ref", "--short", "-q", "HEAD") == default else None


def main() -> int:
    """任一目標位在預設分支上就擋下。"""
    parser = argparse.ArgumentParser(description="擋下預設分支上的改動與提交")
    hr.add_host_args(parser)
    args = parser.parse_args()
    ctx = hr.read_context(adapter=args.adapter, event="pre_tool", cli_files=args.files)
    # 輸入讀不到檔案路徑時退回專案根：寧可照專案目前的分支判斷，也不放行。
    for path in ctx.files or (ctx.project_root,):
        if branch := protected_branch(path):
            return hr.emit_deny(
                ctx, f"拒絕在 {branch} 上改動或提交：先開分支（wt switch --create <type>/<簡述>）。"
            )
    return hr.emit_pass(ctx)


if __name__ == "__main__":
    sys.exit(main())
