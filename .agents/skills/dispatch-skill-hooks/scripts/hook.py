#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""一個事件一條宿主掛鉤：讀同一個技能目錄下各技能的 host-hook.json，分派給它們的 scripts/hook.py。

分派（宿主呼叫）：stdin 原樣交給每個適用的技能掛鉤、平行執行，再把結果併成一份宿主看得懂的回應。
任一個要求阻擋就阻擋，訊息全部串起來。

    hook.py --adapter claude --host claude --event post_tool
    hook.py --adapter plain --files a.qmd b.yml          # 對這些檔案跑編輯類檢查

全量檢查（git hook 與 CI 呼叫）：不分事件，每個有編輯後或收尾檢查的技能跑一次，任一個沒過就非零結束；一次查很多檔案，時限給到上限。

    hook.py --check --all                                # 追蹤與未追蹤（未忽略）的全部檔案
    hook.py --check --staged [--only 技能]               # git 暫存區（含刪除）

編輯類的全量檢查不看 skills-lock.json 列的技能副本；專案自己寫的技能照常檢查。

管理：
    hook.py --install [--dry-run] [--host 代號] [--user]   接上派發器；只改自己那一條，其他掛鉤不動
    hook.py --status                                       列出技能掛鉤、是否啟用、哪些事件還沒接、接線是不是最新

宣告（host-hook.json）與專案開關（.agents/dispatch-hooks.json）的格式見 manifest.py，宿主設定檔的接線在 wiring.py。
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).absolute().parent))  # 不 resolve：manifest.py 以自己的路徑找技能目錄
import _hook_runtime as hr
from manifest import (
    CONFIG,
    EVENTS,
    ROOT,
    SKILLS,
    TIMEOUT,
    Hook,
    Switches,
    declared,
    user_layer,
)
from wiring import install, status, wired

MARGIN = 10  # 秒；單一技能逾時要早於宿主，才來得及把其他結果交回去
BATCH_CHARS = 30_000  # 全量檢查一次傳給掛鉤的檔名總長；Windows 的命令列上限是 32767


# ── 分派 ──────────────────────────────────────────────────────────────────


def project_covers(project: Path, skill: str, host: str, event: str) -> bool:
    """使用者層用：專案自己的派發器已經負責這個技能，就不再跑一次。"""
    sources = (host, *hr.hosts()[host].get("reads", []))
    return (project / ".agents" / "skills" / skill / "host-hook.json").is_file() and any(
        wired(project, source, event) for source in sources
    )


def hook_command(hook: Hook, adapter: str, files: list[str] | None) -> list[str]:
    """`--` 之後的參數歸技能的檢查腳本，所以檔案清單放在它前面；其他參數不往後移，免得被 --files 當成檔名。"""
    script = SKILLS / hook.skill / "scripts" / "hook.py"
    cut = hook.args.index("--") if "--" in hook.args else len(hook.args)
    names = [] if files is None else ["--files", *files]
    return [
        hr.uv(), "run", "--quiet", "--no-project", str(script), "--adapter", adapter,
        *hook.args[:cut], *names, *hook.args[cut:],
    ]


def run_one(hook: Hook, raw: str, adapter: str, files: list[str] | None) -> tuple[str, str]:
    """執行一個技能掛鉤，回傳（pass｜block｜warn, 訊息）。"""
    limit = min(hook.timeout, TIMEOUT - MARGIN)
    try:
        done = subprocess.run(
            hook_command(hook, adapter, files), input=raw, capture_output=True,
            encoding="utf-8", errors="replace", timeout=limit, check=False,
            env={**os.environ, **hr.UTF8_CHILD, hr.REPORT_ENV: "1", hr.DEADLINE_ENV: f"{time.time() + limit:.3f}"},
        )
    except subprocess.TimeoutExpired:
        return "warn", f"{hook.skill} 的掛鉤超過 {limit} 秒，略過"
    except OSError as e:
        return "warn", f"{hook.skill} 的掛鉤無法執行：{e}"
    if report := hr.read_report(done.stdout):
        return report
    tail = (done.stderr.strip() or "沒有回報結果").splitlines()[-1]
    return "warn", f"{hook.skill} 的掛鉤執行失敗（結束碼 {done.returncode}）：{tail}"


def dispatch(args: argparse.Namespace) -> int:
    raw = "" if args.files is not None or sys.stdin.isatty() else sys.stdin.read()
    sys.stdin = io.StringIO(raw)
    ctx = hr.read_context(adapter=args.adapter, event=args.event, cli_files=args.files)
    if ctx.stdin_error:
        return hr.emit_env(ctx, ctx.stdin_error)
    wiring = args.host or ctx.host or ctx.adapter  # 這條接線寫在誰的設定檔
    host = ctx.host or wiring  # 實際執行的宿主：有些宿主也讀別人的設定檔
    if ctx.interrupted or (host != wiring and wired(ROOT, host, args.event)):
        return hr.emit_pass(ctx)  # 不是一輪正常結束，或這個宿主另有自己的接線，由那一條負責
    hooks, broken = declared()
    try:
        switches = Switches.load()
    except (OSError, ValueError) as e:
        return hr.emit_env(ctx, f"讀不了 {CONFIG.name}，這次不分派：{e}")
    todo = [switches.apply(h) for h in hooks if h.event == args.event and switches.on(h, host, wiring) and h.applies(ctx)]
    if ctx.files:  # 這次碰到的檔案全被專案排除，就不啟動
        names = [project_path(str(f)) for f in ctx.files]
        todo = [h for h in todo if switches.keep(h.skill, names)]
    if user_layer() and host in hr.hosts():
        todo = [h for h in todo if not project_covers(ctx.project_root, h.skill, host, h.event)]
    results = [("warn", line) for line in [*broken, *switches.missing()]]
    if todo:
        with ThreadPoolExecutor(len(todo)) as pool:
            results += pool.map(lambda h: run_one(h, raw, ctx.adapter, args.files), todo)
    blocks, warnings, notes = ([m for kind, m in results if kind == want and m] for want in ("block", "warn", "pass"))
    if blocks:
        emit = hr.emit_deny if ctx.event == "pre_tool" else hr.emit_fail
        return emit(ctx, "\n\n".join([*blocks, *warnings]))
    note = "\n".join(notes) or None
    return hr.emit_env(ctx, "；".join(warnings), note) if warnings else hr.emit_pass(ctx, note)


# ── 全量檢查 ──────────────────────────────────────────────────────────────


def file_checks(hooks: list[Hook], switches: Switches) -> list[Hook]:
    """每個技能挑一個掛鉤代表它的檔案檢查：有編輯後掛鉤就用它的參數，否則用收尾的。

    兩個都停用才算停用這個技能；只停用編輯後的，也不改用收尾的：收尾掛鉤多半只看工作樹的改動，不看檔案清單。
    """
    hooks = [h for h in hooks if h.event == "stop" or (h.event, h.tool) == ("post_tool", "edit")]
    enabled = {h.skill for h in hooks if switches.on(h)}
    picked: dict[str, Hook] = {}
    for hook in hooks:
        if hook.skill in enabled and (hook.event == "post_tool" or hook.skill not in picked):
            picked[hook.skill] = hook
    return [switches.apply(hook) for hook in picked.values()]


def git_files(*command: str) -> list[str]:
    done = subprocess.run(["git", "-c", "core.quotepath=off", *command, "-z"], cwd=ROOT, capture_output=True, check=False)
    if done.returncode:
        raise ValueError(f"git {command[0]} 失敗：{done.stderr.decode('utf-8', 'replace').strip()}")
    return [name for name in done.stdout.decode("utf-8", "surrogateescape").split("\0") if name]


def project_path(name: str) -> str:
    """命令列給的路徑相對於目前目錄；掛鉤在專案根執行，改成相對專案根。"""
    path = Path(name).resolve()
    root = ROOT.resolve()
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)


def batches(files: list[str]) -> list[list[str]]:
    """檔名總長超過上限時依序切開；單一路徑本身超長仍原樣送出。"""
    found: list[list[str]] = []
    size = BATCH_CHARS
    for name in files:
        if size + len(name) + 3 > BATCH_CHARS:  # 3：引號與分隔的空白
            found.append([])
            size = 0
        found[-1].append(name)
        size += len(name) + 3
    return found


def own_files(files: list[str]) -> list[str]:
    """拿掉裝來的技能副本（skills-lock.json 列的那些）：附的範本與錯誤樣本由來源 repo 檢查。"""
    try:
        names = json.loads((ROOT / "skills-lock.json").read_text(encoding="utf-8"))["skills"]
        copies = [(SKILLS / name).resolve() for name in names]
    except (OSError, ValueError, KeyError, TypeError):
        return files  # 沒有或讀不了鎖定檔：寧可全部檢查

    def copied(name: str) -> bool:
        path = (ROOT / name).resolve()  # 宿主的逐技能軟連結（如 .claude/skills/<名稱>）指到的也是副本
        return any(path.is_relative_to(copy) for copy in copies)

    return [name for name in files if not copied(name)]


def check_one(hook: Hook, files: list[str]) -> tuple[str, bool, str]:
    """回傳（技能, 是否通過, 沒通過時的輸出）。"""
    env = {k: v for k, v in os.environ.items() if k != hr.REPORT_ENV} | hr.UTF8_CHILD
    passed, outputs = True, []
    for batch in batches(files):
        try:
            done = subprocess.run(
                hook_command(hook, "plain", batch), cwd=ROOT, capture_output=True,
                encoding="utf-8", errors="replace", timeout=TIMEOUT, check=False,
                env=env | {hr.DEADLINE_ENV: f"{time.time() + TIMEOUT:.3f}"},  # 全量檢查每批給到上限，不照編輯後的時限
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            return hook.skill, False, f"無法執行：{e}"
        if done.returncode:
            passed = False
            outputs += [text for text in (done.stdout.strip(), done.stderr.strip()) if text]
    return hook.skill, passed, "\n".join(outputs)


def check(args: argparse.Namespace) -> int:
    hooks, broken = declared()
    switches = Switches.load()
    switches.remind()
    todo = file_checks(hooks, switches)
    if problems := [*broken, *switches.missing()] or ([] if todo else ["沒有任何啟用的檔案檢查"]):
        print("\n".join(problems), file=sys.stderr)
        return 1
    if args.only:
        if unknown := set(args.only) - {h.skill for h in todo}:
            print(f"沒有這個檔案檢查：{', '.join(sorted(unknown))}（可用：{', '.join(h.skill for h in todo)}）", file=sys.stderr)
            return 2
        todo = [h for h in todo if h.skill in args.only]
    if args.all:
        files = git_files("ls-files", "--cached", "--others", "--exclude-standard")
    elif args.staged:
        files = git_files("diff", "--cached", "--name-only", "--relative")
    else:
        files = [project_path(name) for name in args.files]
    print(f"檢查 {len(todo)} 個技能、{len(files)} 個檔案", flush=True)
    if not files:
        return 0
    own = own_files(files)
    with ThreadPoolExecutor(len(todo)) as pool:  # 收尾檢查看整個專案，不靠清單挑檔，清單濾空了也要跑
        results = list(pool.map(lambda h: check_one(h, switches.keep(h.skill, files if h.event == "stop" else own)), todo))
    for skill, passed, output in results:
        print(f"{'✓' if passed else '✗'} {skill}")
        if not passed:
            print("\n".join(f"    {line}" for line in output.splitlines()))
    return 0 if all(passed for _, passed, _ in results) else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="把一條宿主掛鉤分派給各技能的 hook.py")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--install", action="store_true", help="接上派發器（先取得使用者同意）")
    mode.add_argument("--status", action="store_true", help="列出技能掛鉤、接線缺口與過期的接線")
    mode.add_argument("--check", action="store_true", help="跑全部技能的檔案檢查，搭配 --all、--staged 或 --files")
    ap.add_argument("--all", action="store_true", help="--check 檢查追蹤與未追蹤（未忽略）的全部檔案")
    ap.add_argument("--staged", action="store_true", help="--check 檢查 git 暫存區（含刪除）")
    ap.add_argument("--only", action="append", metavar="技能", help="--check 只跑這個技能（可重複）")
    ap.add_argument("--dry-run", action="store_true", help="--install 只列出會改哪些檔案")
    ap.add_argument("--user", action="store_true", help="--install 接在使用者層（所有專案），只跑宣告了 user_args 的掛鉤")
    ap.add_argument("--event", choices=EVENTS, default="post_tool", help="宿主事件（預設 post_tool）")
    ap.add_argument("--host", choices=hr.hosts(), help="這條接線屬於哪個宿主；--install 時另外新接這一個")
    hr.add_host_args(ap)
    args = ap.parse_args(argv)
    if args.check:
        if sum((args.all, args.staged, args.files is not None)) != 1:
            ap.error("--check 要搭配 --all、--staged、--files 其中一個")
    elif args.all or args.staged or args.only:
        ap.error("--all、--staged、--only 只給 --check 用")
    elif not args.install and not args.status:
        return dispatch(args)
    try:
        if args.check:
            return check(args)
        return install(args) if args.install else status()
    except (OSError, ValueError) as e:
        print(f"{CONFIG.name}：{e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
