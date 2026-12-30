"""跨宿主的 hook 協定轉接層（只用標準函式庫）。

技能的 `scripts/hook.py` 只寫「檢查什麼」；這裡負責：
1. 讀 stdin JSON 或命令列的 `--files`／`--command`，正規化成 `HookContext`。
2. 列出 git 工作樹改過的檔案（git 回報的路徑相對 repo 根，再濾到專案目錄之下）。
3. 把檢查結果翻成各宿主的輸出與結束碼；由派發器呼叫時改交一行中立格式的結果，由派發器合併後再翻譯。
4. 替技能執行檢查腳本（`run_uv`），時限取自派發器給的期限（`budget`）：時限只宣告在技能的 `host-hook.json`。

宿主的設定檔、事件與工具名、環境變數和文件出處在同名的 `hook_runtime.toml`；這裡只有協定（adapter），
一種協定可以有多個宿主用。輸入只讀各宿主文件寫明的欄位，不猜別名。

各協定的輸出（2026-12-22 依清單裡的文件核對）：
- claude（Claude Code、Grok Build 終端版）：exit 2 擋下，stderr 交給 agent（PreToolUse 擋工具、PostToolUse 把 stderr 給
  agent、Stop 讓對話繼續）；exit 0 讀 stdout JSON。Stop 的輸入 `stop_hook_active` 為真，表示這一輪已經因收尾 hook 續跑過。
- cursor（Grok Build 桌面版）：exit 0 讀 stdout JSON；exit 2 等同 `permission: "deny"`。權限類事件回傳的 JSON 不合格式會擋下
  動作，所以放行也回 `permission: "allow"`。`stop` 以 `followup_message` 續跑，輸入帶 `loop_count`。每個 agent 事件的共同欄位是
  `conversation_id`，`session_id` 只有部分事件有，所以 session 鍵取前者。
- gemini：exit 0 讀 stdout JSON，`decision: "deny"` 時 `reason` 交給 agent（AfterTool 取代工具結果、AfterAgent 當成新提示要求
  重做）；exit 2 以 stderr 為理由。
- antigravity：非零結束碼與逾時一律放行，所以一律結束碼 0。PreToolUse 以 `decision: "deny"` 擋下；沒有意見時什麼都不印：
  `{}` 會被當成拒絕（2026-12-09 以 `agy -p` 實跑），`allow` 是自動核准工具，不拿它表示通過。PostToolUse 只能用
  `overwriteResult` 取代工具結果。Stop 以 `decision: "continue"` 續跑，之後的 Stop hook 這次跳過；續跑後 `continuationActive`
  實跑仍是 false，所以 `executionNum > 0` 也算已續跑過。`terminationReason` 屬於 `AGY_INTERRUPTED` 時不阻擋。
  hook 行程的工作目錄是 `hooks.json` 所在目錄，專案根取自輸入的 `workspacePaths`。

本檔與 `hook_runtime.toml` 由 repo 的 `scripts/sync.py` 複製成各技能的 `scripts/_hook_runtime.*`；
技能執行期只匯入自己目錄內的副本，不匯入 repo 根。
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import json
import os
import subprocess
import sys
import time
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: 派發器執行技能的 hook.py 時設這個變數：結果改印一行中立格式，不翻成宿主的輸出
REPORT_ENV = "SKILL_HOOK_REPORT"
#: 派發器執行技能的 hook.py 時設這個變數：這次執行的期限（Unix 秒），到了會被派發器砍掉
DEADLINE_ENV = "SKILL_HOOK_DEADLINE"
#: 秒；檢查要比期限早這麼久收工，才來得及把結果整理好交回去
GRACE = 5.0
DIRECT_LIMIT = 600  # 秒；直接執行（命令列、pre-commit）沒有派發器給的期限時的上限
#: 子行程一律用 UTF-8 輸出，崩潰訊息也讀得回來（Windows 管線預設是地區編碼）
UTF8_CHILD = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}

# Antigravity 的 terminationReason：這些是被中斷或另有 hook 要求結束。沒列到的值照常檢查，continuationActive 防迴圈
AGY_INTERRUPTED = frozenset(
    {
        "USER_CANCELED",
        "ERROR",
        "MAX_INVOCATIONS",
        "MAX_FORCED_INVOCATIONS",
        "MAX_TOKEN_BUDGET_EXCEEDED",
        "TERMINAL_CUSTOM_HOOK",
        "INJECTED_RESPONSE",
    }
)


@functools.cache
def hosts() -> dict[str, dict[str, Any]]:
    """宿主清單 {代號: 設定}；欄位說明在資料檔開頭。用到才讀：只借 `utf8_stdio` 這類函式的腳本不需要它。"""
    return tomllib.loads(Path(__file__).with_suffix(".toml").read_text(encoding="utf-8"))


def host_env() -> tuple[str, ...]:
    """宿主會帶給掛鉤、也會影響判斷的環境變數名稱；測試要先清掉它們，才不受執行測試的那個宿主影響。"""
    names = [h["project_dir"] for h in hosts().values() if "project_dir" in h]
    names += [name for h in hosts().values() for name in h.get("env", [])]
    return tuple(dict.fromkeys(names))


def uv() -> str:
    """uv 執行檔。`uv run` 把自己的路徑放在 `UV`，照同一支跑；不是由 uv 啟動時從 PATH 找。"""
    return os.environ.get("UV") or "uv"


def budget(requested: float | None = None) -> float:
    """這次檢查可以用幾秒。

    由派發器執行時取它給的期限（技能在 `host-hook.json` 宣告的 `timeout_seconds`）再留 `GRACE` 秒收尾；
    `requested`（命令列的 `--timeout`）只能再縮短。直接執行時沒有期限，用 `requested` 或 `DIRECT_LIMIT`。
    """
    limit = requested
    with contextlib.suppress(KeyError, ValueError):
        remaining = float(os.environ[DEADLINE_ENV]) - time.time() - GRACE
        limit = remaining if limit is None else min(limit, remaining)
    return max(1.0, DIRECT_LIMIT if limit is None else limit)


@dataclass(frozen=True)
class Done:
    """`run_uv` 的結果。`problem` 有值表示沒跑完（找不到 uv、無法啟動、逾時），這時其他欄位沒有意義。"""

    returncode: int = 0
    stdout: str = ""
    stderr: str = ""
    problem: str | None = None


def run_uv(args: Sequence[str | os.PathLike[str]], *, timeout: float, cwd: Path | None = None) -> Done:
    """執行 `uv run --quiet <args…>` 並收下輸出（UTF-8）。跑不起來或逾時不拋例外，原因放在 `Done.problem`。"""
    command = [uv(), "run", "--quiet", *map(os.fspath, args)]
    try:
        done = subprocess.run(
            command,
            cwd=cwd,
            check=False,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1.0, timeout),
            env={**os.environ, **UTF8_CHILD},
        )
    except FileNotFoundError:
        return Done(problem="找不到 uv（https://docs.astral.sh/uv/）")
    except OSError as e:
        return Done(problem=f"uv 無法執行：{e}")
    except subprocess.TimeoutExpired:
        return Done(problem=f"超過 {timeout:.0f} 秒沒有跑完")
    return Done(done.returncode, done.stdout, done.stderr)


def utf8_stdio() -> None:
    """把 stdin／stdout／stderr 切成 UTF-8（Windows 管線預設是地區編碼，例如 cp950）。"""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            with contextlib.suppress(OSError, ValueError):
                stream.reconfigure(encoding="utf-8")


@dataclass(frozen=True)
class HookContext:
    adapter: str
    event: str  # pre_tool、post_tool、stop、session_start、session_end
    tool_name: str
    files: tuple[Path, ...]
    command: str | None
    content: str | None  # 整檔寫入工具（如 Write）要寫的內容；編輯片段的工具沒有
    work_dir: Path
    project_root: Path
    session_id: str | None  # 這段對話的穩定識別
    stop_hook_active: bool
    stdin_error: str | None = None
    interrupted: bool = False  # 收尾不是正常結束（使用者取消、出錯、工作階段結束），不該要求續跑
    host: str | None = None  # 從輸入認出的宿主代號（`hosts()` 的鍵）；認不出來是 None


def add_host_args(parser: argparse.ArgumentParser, *, files: bool = True, command: bool = False) -> None:
    """各技能 hook 共用的宿主參數；說明只寫在這裡，命令列介面才不會各說各話。

    順便把標準串流切成 UTF-8：`--help` 與參數錯誤在 `parse_args` 裡就印出中文。
    """
    utf8_stdio()
    parser.add_argument(
        "--adapter",
        choices=("auto", *dict.fromkeys(h["adapter"] for h in hosts().values()), "plain"),
        default="auto",
        help="宿主的輸入與輸出協定；plain 給命令列用（預設 auto，依輸入判斷）",
    )
    if files:
        parser.add_argument(
            "--files",
            nargs="*",
            metavar="PATH",
            help="不讀 stdin，直接檢查這些檔案（plain 模式，給 pre-commit 與命令列用）",
        )
    if command:
        parser.add_argument("--command", metavar="CMD", help="不讀 stdin，直接檢查這行 shell 指令（plain 模式）")


def _git_toplevel(cwd: Path) -> Path | None:
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
    except (FileNotFoundError, subprocess.CalledProcessError, OSError):
        return None
    out = r.stdout.strip()
    return Path(out).resolve() if out else None


def _host_of(data: dict[str, Any]) -> str | None:
    """從輸入認出實際的宿主；認不出來回傳 None。不看環境變數：巢狀執行時會繼承到別的宿主的。"""
    return next(
        (name for name, host in hosts().items() if any(set(keys) <= data.keys() for keys in host.get("payload", []))),
        None,
    )


def _detect_adapter(requested: str, data: dict[str, Any]) -> str:
    if requested != "auto":
        return requested
    host = _host_of(data) or next(
        (name for name, host in hosts().items() if any(os.environ.get(v) for v in host.get("env", []))), "claude"
    )
    return hosts()[host]["adapter"]


def _tool_input(data: dict[str, Any], name: str) -> Any:
    """工具參數 `name`；宿主替它取了別的鍵名（清單的 `input`）時也讀得到。"""
    args = data.get("tool_input")
    if not isinstance(args, dict):
        return None
    aliases = hosts().get(_host_of(data) or "", {}).get("input", {}).get(name, [])
    return next((args[key] for key in (name, *aliases) if key in args), None)


def _native_str(primary: Any, fallback: Any = None) -> str | None:
    """先取工具參數，沒有才取該事件最上層的同名欄位。只接受非空白字串。"""
    for raw in (primary, fallback):
        if isinstance(raw, str) and raw.strip():
            return raw
    return None


def _stdin_path(data: dict[str, Any]) -> str | None:
    """`tool_input.file_path`，或 cursor 檔案事件最上層的 `file_path`。"""
    return _native_str(_tool_input(data, "file_path"), data.get("file_path"))


def _stdin_command(data: dict[str, Any]) -> str | None:
    """`tool_input.command`，或 cursor `beforeShellExecution` 最上層的 `command`。"""
    for raw in (_tool_input(data, "command"), data.get("command")):
        if isinstance(raw, str):
            return raw
    return None


def _stdin_content(data: dict[str, Any]) -> str | None:
    """整檔寫入工具的內容。cursor `beforeReadFile` 最上層的 `content` 是檔案現況，不是即將寫入的內容，所以不讀。"""
    content = _tool_input(data, "content")
    return content if isinstance(content, str) else None


def _antigravity_call(data: dict[str, Any]) -> tuple[str, str | None, str | None, str | None]:
    """Antigravity 的 `toolCall`：(工具名, 要寫的檔案, 要跑的指令, 整檔內容)。

    只在寫檔工具取 `Path`，matcher 設太寬時讀檔不會被擋。
    """
    call = data.get("toolCall")
    call = call if isinstance(call, dict) else {}
    name = str(call.get("name") or "")
    args = call.get("args")
    args = args if isinstance(args, dict) else {}
    tools = hosts()["antigravity"]["tools"]
    path = _native_str(args.get("Path")) if name in tools["edit"] else None
    command = _native_str(args.get("CommandLine")) if name in tools["shell"] else None
    content = args.get("Content") if name == "write_file" and not args.get("Append") else None
    return name, path, command, content if isinstance(content, str) else None


def _antigravity_root(data: dict[str, Any], cwd: Path | None) -> Path | None:
    """`workspacePaths` 裡這次要檢查的那一個；輸入沒帶工作區時回傳 None。

    順序：`hooks.json` 所屬的工作區（hook 行程跑在它的 `.agents/`）、含 agent 目前目錄的、第一個。
    """
    raw = data.get("workspacePaths")
    roots = [Path(r).resolve() for r in raw if isinstance(r, str) and r.strip()] if isinstance(raw, list) else []
    if not roots:
        return None
    here = Path.cwd().resolve()
    if here.name == ".agents" and here.parent in roots:
        return here.parent
    containing = [r for r in roots if cwd and cwd.is_relative_to(r)]
    return max(containing, key=lambda r: len(r.parts)) if containing else roots[0]


def _read_stdin_json() -> tuple[dict[str, Any], str | None]:
    try:
        raw = "" if sys.stdin.isatty() else sys.stdin.read()
    except OSError as e:
        return {}, f"讀取 hook stdin 失敗：{e}"
    if not raw.strip():
        return {}, None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}, "hook 讀不到合法的 JSON 輸入"
    if not isinstance(parsed, dict):
        return {}, "hook JSON 輸入最上層須為物件"
    return parsed, None


def read_context(
    *,
    adapter: str = "auto",
    event: str = "post_tool",
    cli_files: list[str] | None = None,
    cli_command: str | None = None,
) -> HookContext:
    """讀取 hook 輸入並組出 `HookContext`。

    給了 `cli_files`（空串列也算）或 `cli_command` 就不讀 stdin，`auto` 視為 plain。
    壞 JSON 不拋例外，改放進 `stdin_error`，由呼叫端決定怎麼回報。
    """
    utf8_stdio()
    from_cli = cli_files is not None or cli_command is not None
    data, stdin_error = ({}, None) if from_cli else _read_stdin_json()

    tool_name = str(data.get("tool_name") or "")
    resolved = "plain" if from_cli and adapter == "auto" else _detect_adapter(adapter, data)
    agy = resolved == "antigravity"

    cwd_val = data.get("cwd")
    has_cwd = isinstance(cwd_val, str) and bool(cwd_val.strip())
    cwd = Path(cwd_val).resolve() if has_cwd else None
    # antigravity 沒有專案根變數；環境裡別的宿主的變數是繼承來的，輸入的工作區優先
    workspace = _antigravity_root(data, cwd) if agy else None
    work_dir = cwd or workspace or Path.cwd().resolve()
    variables = (os.environ.get(h["project_dir"], "") for h in hosts().values() if "project_dir" in h)
    proj_env = next((v for v in variables if v.strip()), None)
    if workspace:
        project_root = workspace
    elif proj_env:
        project_root = Path(proj_env).resolve()
    elif has_cwd:
        project_root = work_dir
    else:
        project_root = _git_toplevel(work_dir) or work_dir

    if agy:
        tool_name, one, command, content = _antigravity_call(data)
        if event == "post_tool" and data.get("error"):
            one = None  # 工具本身失敗：不檢查，免得用檢查訊息蓋掉它的錯誤
    else:
        one, command, content = _stdin_path(data), _stdin_command(data), _stdin_content(data)

    raw_paths = cli_files if cli_files is not None else [one] if one else []
    files = tuple(p if p.is_absolute() else work_dir / p for p in map(Path, raw_paths))

    # cursor 的 stop 沒有 stop_hook_active，改看 loop_count（已自動續跑幾次）；
    # antigravity 看 continuationActive 與 executionNum（實跑前者續跑後仍是 false）
    counts = [data.get("loop_count"), data.get("executionNum") if agy else None]
    retrying = (
        bool(data.get("stop_hook_active"))
        or any(isinstance(n, int) and n > 0 for n in counts)
        or (agy and bool(data.get("continuationActive")))
    )
    session_key = {"cursor": "conversation_id", "antigravity": "conversationId"}.get(resolved, "session_id")
    session = data.get(session_key)
    host = _host_of(data)
    turn_end = hosts().get(host or "", {}).get("turn_end", {})
    interrupted = event == "stop" and (
        str(data.get("terminationReason")) in AGY_INTERRUPTED
        if agy
        else any(data.get(key) not in (None, value) for key, value in turn_end.items())
    )

    return HookContext(
        adapter=resolved,
        event=event,
        tool_name=tool_name,
        files=files,
        command=cli_command if cli_command is not None else command,
        content=content,
        work_dir=work_dir,
        project_root=project_root,
        session_id=session if isinstance(session, str) and session else None,
        stop_hook_active=retrying,
        stdin_error=stdin_error,
        interrupted=interrupted,
        host=host,
    )


def git_changed_files(root: Path, *, include_deleted: bool = False) -> list[Path] | None:
    """工作樹裡相對 HEAD 改過、新增或未追蹤，且位於 `root` 之下的檔案。

    `git status --porcelain` 的路徑一律相對 repo 根，所以先找 repo 根再濾回 `root`，
    monorepo 子目錄才不會組錯路徑。找不到 git 或不在 repo 內時回傳 None。
    `include_deleted` 時，改名的原路徑和刪除的檔案一樣列入。
    """
    top = _git_toplevel(root)
    if top is None:
        return None
    try:
        r = subprocess.run(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=top,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
    except (FileNotFoundError, subprocess.CalledProcessError, OSError):
        return None

    resolved_root = root.resolve()
    out: list[Path] = []
    tokens = iter(r.stdout.split("\0"))
    for entry in tokens:
        if len(entry) < 4:
            continue
        status, rel_path = entry[:2], entry[3:]
        rel_paths = [rel_path]
        if "R" in status or "C" in status:
            origin = next(tokens, None)  # 改名或複製會多帶一筆原路徑
            if include_deleted and "R" in status and origin:
                rel_paths.append(origin)
        if not include_deleted and "D" in status:
            continue
        for path in rel_paths:
            candidate = (top / path).resolve()
            if candidate == resolved_root or candidate.is_relative_to(resolved_root):
                out.append(candidate)
    return out


def _print_json(obj: dict[str, Any]) -> None:
    print(json.dumps(obj, ensure_ascii=False))


def _report(kind: str, message: str | None) -> int:
    _print_json({"skill_hook": kind, "message": message or ""})
    return 0


def read_report(stdout: str) -> tuple[str, str] | None:
    """派發器讀技能 hook 交回的（類別, 訊息）；類別是 pass、block、warn。沒有這一行時回傳 None。"""
    for line in reversed(stdout.splitlines()):
        with contextlib.suppress(ValueError, KeyError, TypeError):
            data = json.loads(line)
            return data["skill_hook"], data["message"]
    return None


def _agent_note(ctx: HookContext, note: str | None) -> dict[str, Any]:
    """編輯後交給 agent 的補充脈絡；只有 claude 與 gemini 有這個欄位。"""
    if not note or ctx.event != "post_tool" or ctx.adapter not in {"claude", "gemini"}:
        return {}
    extra = {"hookEventName": "PostToolUse"} if ctx.adapter == "claude" else {}
    return {"hookSpecificOutput": {**extra, "additionalContext": note}}


def _antigravity_no_opinion(ctx: HookContext) -> None:
    """沒有意見。PreToolUse 什麼都不印（`{}` 與空的 decision 會被當成拒絕）；其他事件回空物件。"""
    if ctx.event != "pre_tool":
        _print_json({})


def emit_pass(ctx: HookContext, note: str | None = None) -> int:
    """通過。`note` 只在編輯後（post_tool）交給 agent 當補充脈絡；plain 模式印到 stdout。"""
    if os.environ.get(REPORT_ENV):
        return _report("pass", note)
    if ctx.adapter == "plain":
        if note:
            print(note)
        return 0
    if ctx.adapter == "antigravity":
        _antigravity_no_opinion(ctx)
        return 0
    if ctx.adapter == "cursor":
        _print_json({"permission": "allow"} if ctx.event == "pre_tool" else {})
        return 0
    if payload := _agent_note(ctx, note):
        _print_json(payload)
    return 0


def emit_fail(ctx: HookContext, message: str) -> int:
    """內容沒過檢查：把問題交回 agent 要它修（plain 模式結束碼 1）。

    收尾事件已因本 hook 續跑過（`stop_hook_active`）仍沒過時，改成提醒、不再阻擋：
    違規可能早於這次對話或 agent 修不了，一直擋只會卡到宿主的續跑上限。
    """
    if os.environ.get(REPORT_ENV):
        return _report("block", message)
    if ctx.adapter == "plain":
        print(message, file=sys.stderr)
        return 1
    if ctx.event == "stop" and ctx.stop_hook_active:
        return emit_env(ctx, f"收尾檢查仍未通過（已續跑過一次，不再阻擋）：\n{message}")
    if ctx.event == "stop" and ctx.interrupted:
        return emit_env(ctx, f"收尾檢查未通過（這一輪不是正常結束，不阻擋）：\n{message}")
    if ctx.adapter == "antigravity":
        if ctx.event == "stop":
            _print_json({"decision": "continue", "reason": message})
            return 0
        if ctx.event == "post_tool":
            _print_json({"overwriteResult": f"工具已執行，但執行後的檢查沒過（這段訊息取代原本的工具結果）：\n{message}"})
            return 0
        return emit_deny(ctx, message)
    if ctx.adapter == "cursor":
        if ctx.event == "stop":
            _print_json({"followup_message": message})
            return 0
        print(message, file=sys.stderr)
        return 2
    if ctx.adapter == "gemini":
        _print_json({"decision": "deny", "reason": message})
        return 0
    print(message, file=sys.stderr)
    return 2


def emit_deny(ctx: HookContext, message: str) -> int:
    """工具執行前（pre_tool）擋下這個動作，理由同時給使用者與 agent。"""
    if os.environ.get(REPORT_ENV):
        return _report("block", message)
    if ctx.adapter == "plain":
        print(message, file=sys.stderr)
        return 1
    if ctx.adapter == "cursor":
        _print_json({"permission": "deny", "user_message": message, "agent_message": message})
        return 0
    if ctx.adapter in {"gemini", "antigravity"}:
        _print_json({"decision": "deny", "reason": message})
        return 0
    _print_json(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": message,
            }
        }
    )
    return 0


def emit_env(ctx: HookContext, message: str, note: str | None = None) -> int:
    """執行環境有問題（缺工具、逾時、壞輸入）：不擋編輯，只提醒使用者；plain 模式結束碼 2。

    `note` 是其他檢查通過時給 agent 的補充脈絡，和提醒放進同一份輸出。
    """
    if os.environ.get(REPORT_ENV):
        return _report("warn", message)
    if ctx.adapter == "plain":
        if note:
            print(note)
        print(message, file=sys.stderr)
        return 2
    if ctx.adapter == "antigravity":
        _antigravity_no_opinion(ctx)
        print(message, file=sys.stderr)  # 沒有給使用者的欄位，只進宿主的 log
        return 0
    if ctx.adapter == "cursor":
        _print_json({"permission": "allow", "user_message": message} if ctx.event == "pre_tool" else {})
        print(message, file=sys.stderr)
        return 0
    _print_json({"systemMessage": message, **_agent_note(ctx, note)})
    return 0
