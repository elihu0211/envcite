#!/bin/sh
# .agents/skills/guard-default-branch 的離線測試：用暫時的 git repo 與 worktree，不連網。
#   sh ci/test-guard-default-branch.sh
# 重點情境：hook 的工作目錄在 main 工作樹、被編輯檔卻在別的 worktree（不可誤擋）。
set -u
here=$(cd "$(dirname "$0")" && pwd)
script="$here/../.agents/skills/guard-default-branch/scripts/hook.py"
python=${PYTHON:-python3}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# Git Bash 的 /tmp 路徑原生 Python 讀不到，JSON 裡要給原生路徑。
command -v cygpath >/dev/null 2>&1 && tmp=$(cygpath -m "$tmp")
unset CLAUDE_PROJECT_DIR GEMINI_PROJECT_DIR CURSOR_PROJECT_DIR
fail=0

git init -q -b main "$tmp/main"
git -C "$tmp/main" -c user.name=t -c user.email=t@t commit -q --allow-empty -m init
git -C "$tmp/main" update-ref refs/remotes/origin/main HEAD
git -C "$tmp/main" symbolic-ref refs/remotes/origin/HEAD refs/remotes/origin/main
git -C "$tmp/main" worktree add -q -b feat/x "$tmp/wt"
mkdir "$tmp/plain"

report() { # 名稱 預期 實際
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1：${3}（預期 ${2}）"; fail=1; fi
}
edit() { # 名稱 allow|deny 工作目錄 stdin
  out=$(cd "$3" && printf '%s' "$4" | "$python" -B "$script" --adapter claude) || out=error
  case "$out" in
    *'"deny"'*) got=deny ;;
    error) got=error ;;
    *) got=allow ;;
  esac
  report "$1" "$2" "$got"
}
commit() { # 名稱 預期結束碼 工作樹
  "$python" -B "$script" --adapter plain --files "$3" >/dev/null 2>&1
  report "$1" "$2" "$?"
}
json() { printf '{"tool_name":"Edit","tool_input":{"file_path":"%s"}}' "$1"; }

edit 'main 工作樹的檔案 → 擋'                    deny  "$tmp/main" "$(json "$tmp/main/a.txt")"
edit 'worktree 的檔案，工作目錄在 main → 放行'   allow "$tmp/main" "$(json "$tmp/wt/a.txt")"
edit 'worktree 的新檔（目錄尚未存在）→ 放行'     allow "$tmp/main" "$(json "$tmp/wt/new/dir/a.txt")"
edit 'main 工作樹的新檔（目錄尚未存在）→ 擋'     deny  "$tmp/wt"   "$(json "$tmp/main/new/dir/a.txt")"
edit '不在 git 工作樹的檔案 → 放行'              allow "$tmp/main" "$(json "$tmp/plain/a.txt")"
edit 'JSON 缺 file_path → 依目前目錄（main）→ 擋' deny "$tmp/main" '{"tool_name":"Edit","tool_input":{}}'
commit '提交：main → 擋'       1 "$tmp/main"
commit '提交：worktree → 放行' 0 "$tmp/wt"

exit $fail
