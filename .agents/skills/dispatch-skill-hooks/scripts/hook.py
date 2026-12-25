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

全量檢查（git hook 與 CI 呼叫）：不分事件，每個有檔案檢查的技能跑一次，任一個沒過就非零結束；一次查很多檔案，時限給到上限。

    hook.py --check --all                                # 追蹤與未追蹤（未忽略）的全部檔案
    hook.py --check --staged [--only 技能]               # git 暫存區（含刪除）

管理：
    hook.py --install [--dry-run] [--host 代號] [--user]   接上派發器；只改自己那一條，其他掛鉤不動
    hook.py --status                                       列出技能掛鉤、是否啟用、哪些事件還沒接、接線是不是最新

技能的宣告（host-hook.json）與宿主無關：

    {"hooks": [{"event": "post_tool", "tool": "edit", "files": ["*.yml"], "args": ["--strict"], "timeout_seconds": 300}]}

- event：pre_tool、post_tool、stop、session_start、session_end，一個事件一筆
- tool：edit（編輯檔案）或 shell（執行指令）；工具事件必填，其他事件不寫
- files：檔名樣式，都不符合就不啟動；只給 edit 用，省略就是全部檔案
- args：交給 hook.py 的參數
- timeout_seconds：這個掛鉤的時限，省略時是上限 600；技能的 hook.py 以 `_hook_runtime.budget` 取得，不另外寫死
- user_args：裝在使用者層（所有專案）時改用的參數；沒寫就不在使用者層執行
- 最上層 opt_in: true：預設不執行，專案列進 enable 才啟用

宿主的設定檔、事件名、工具名與逾時單位在 _hook_runtime.toml。
專案的開關是 `.agents/dispatch-hooks.json`：`skip` 停用（`技能`、`技能:事件` 或 `技能:事件:宿主`），`enable` 啟用 opt_in 的技能，
`args`（技能 → 參數清單）附加在那個技能的參數後面。`args` 列到的技能同時是必須在場的宣告，找不到時 `--check` 失敗。
"""

from __future__ import annotations

import argparse
import fnmatch
import io
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path

import _hook_runtime as hr

NAME = "dispatch-skill-hooks"
SKILLS = Path(__file__).absolute().parents[2]  # 不 resolve：逐技能軟連結時要留在專案裡
ROOT = SKILLS.parents[1]
CONFIG = SKILLS.parent / "dispatch-hooks.json"
#: 事件 → 能不能寫 tool
EVENTS = {"pre_tool": True, "post_tool": True, "stop": False, "session_start": False, "session_end": False}
TOOLS = ("edit", "shell")
TIMEOUT = 600  # 秒；寫進宿主設定的上限
MARGIN = 10  # 秒；單一技能逾時要早於宿主，才來得及把其他結果交回去
BATCH_CHARS = 30_000  # 全量檢查一次傳給掛鉤的檔名總長；Windows 的命令列上限是 32767


@dataclass(frozen=True)
class Hook:
    skill: str
    event: str
    tool: str | None = None
    files: tuple[str, ...] = ()
    args: tuple[str, ...] = ()
    timeout: int = TIMEOUT
    opt_in: bool = False

    def applies(self, ctx: hr.HookContext) -> bool:
        if self.tool and ctx.tool_name and not any(ctx.tool_name in h["tools"][self.tool] for h in hr.hosts().values()):
            return False
        return not self.files or any(fnmatch.fnmatch(f.name, g) for f in ctx.files for g in self.files)


def user_layer() -> bool:
    return ROOT == Path.home()


def parse_manifest(skill: str, data: object, *, user: bool = False) -> list[Hook]:
    """把一份 host-hook.json 轉成 Hook；格式不對就拋 ValueError。`user`：只取能裝在使用者層的，參數改用 user_args。"""

    def strings(spec: dict, key: str) -> tuple[str, ...]:
        value = spec.get(key, [])
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError(f"{key} 須為字串清單")
        return tuple(value)

    if not isinstance(data, dict) or not isinstance(data.get("hooks"), list) or not data["hooks"]:
        raise ValueError("最上層須是物件，hooks 是非空清單")
    if unknown := data.keys() - {"hooks", "opt_in"}:
        raise ValueError(f"最上層有不認得的鍵 {', '.join(sorted(unknown))}")
    if not isinstance(data.get("opt_in", False), bool):
        raise ValueError("opt_in 須為 true 或 false")
    found: list[Hook] = []
    seen: set[str] = set()
    for spec in data["hooks"]:
        if not isinstance(spec, dict) or spec.get("event") not in EVENTS:
            raise ValueError(f"event 須為 {'、'.join(EVENTS)} 之一")
        event, tool, limit = spec["event"], spec.get("tool"), spec.get("timeout_seconds", TIMEOUT)
        if unknown := spec.keys() - {"event", "tool", "files", "args", "timeout_seconds", "user_args"}:
            raise ValueError(f"{event} 有不認得的鍵 {', '.join(sorted(unknown))}")
        if event in seen:
            raise ValueError(f"{event} 重複")
        if (tool in TOOLS) if not EVENTS[event] else (tool not in TOOLS):
            raise ValueError(f"{event} 的 tool 須為 {' 或 '.join(TOOLS)}" if EVENTS[event] else f"{event} 不能寫 tool")
        if "files" in spec and tool != "edit":
            raise ValueError(f"{event} 不能寫 files：只有 tool 是 edit 時有檔案")
        if type(limit) is not int or not 0 < limit <= TIMEOUT:
            raise ValueError(f"{event} 的 timeout_seconds 須為 1 到 {TIMEOUT} 的整數")
        seen.add(event)
        args, user_args = (strings(spec, key) for key in ("args", "user_args"))
        if user and "user_args" not in spec:
            continue
        opt_in = data.get("opt_in", False)
        found.append(Hook(skill, event, tool, strings(spec, "files"), user_args if user else args, limit, opt_in))
    return found


def declared() -> tuple[list[Hook], list[str]]:
    """技能目錄裡宣告的掛鉤。宣告壞掉的技能略過並回報，不拖累其他技能。"""
    found: list[Hook] = []
    broken: list[str] = []
    for manifest in sorted(SKILLS.glob("*/host-hook.json")):
        skill = manifest.parent.name
        try:
            hooks = parse_manifest(skill, json.loads(manifest.read_text(encoding="utf-8")), user=user_layer())
            if not (manifest.parent / "scripts" / "hook.py").is_file():
                raise ValueError("沒有 scripts/hook.py")
            found += hooks
        except (OSError, ValueError) as e:
            broken.append(f"{skill}/host-hook.json 用不了：{e}。更新這個技能（npx skills update {skill}）")
    return found, broken


@dataclass
class Switches:
    """`.agents/dispatch-hooks.json`：哪些掛鉤停用、哪些 opt_in 的技能啟用、專案另外帶什麼參數。"""

    skip: list[str] = field(default_factory=list)
    enable: list[str] = field(default_factory=list)
    args: dict[str, list[str]] = field(default_factory=dict)
    unknown: tuple[str, ...] = ()  # 不認得的鍵：不影響分派，只提醒

    @classmethod
    def load(cls) -> Switches:
        if not CONFIG.is_file():
            return cls()
        data = json.loads(CONFIG.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("最上層須是物件")
        lists = {key: data.pop(key) for key in ("skip", "enable") if key in data}
        args = data.pop("args", {})
        if not isinstance(args, dict):
            raise ValueError("args 須是物件（技能 → 參數清單）")
        for key, value in [*lists.items(), *((f"args.{k}", v) for k, v in args.items())]:
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ValueError(f"{key} 須為字串清單")
        return cls(**lists, args=args, unknown=tuple(data))

    def remind(self) -> None:
        if self.unknown:
            print(f"{CONFIG.name} 有不認得的鍵，沒有作用：{', '.join(self.unknown)}（可用 skip、enable、args）", file=sys.stderr)

    def missing(self) -> list[str]:
        """`args` 列到卻不在場的技能。不回報的話，那項檢查和它的參數會默默消失。"""
        return [
            f"{CONFIG.name} 的 args 列了 {name}，但找不到這個技能的掛鉤（沒裝、改名或打錯字）"
            for name in self.args
            if not (SKILLS / name / "host-hook.json").is_file()
        ]

    def apply(self, hook: Hook) -> Hook:
        return replace(hook, args=(*hook.args, *self.args.get(hook.skill, ())))

    def on(self, hook: Hook, *hosts: str) -> bool:
        if hook.opt_in and hook.skill not in self.enable:
            return False
        event = f"{hook.skill}:{hook.event}"
        return not any(key in self.skip for key in (hook.skill, event, *(f"{event}:{h}" for h in hosts)))


# ── 分派 ──────────────────────────────────────────────────────────────────


def wired(root: Path, host: str, event: str) -> bool:
    """`root` 裡這個宿主自己的設定檔有沒有接這個事件的派發器。"""
    try:
        return f"--host {host} --event {event}" in (root / hr.hosts()[host]["file"]).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return False


def project_covers(project: Path, skill: str, host: str, event: str) -> bool:
    """使用者層用：專案自己的派發器已經負責這個技能，就不再跑一次。"""
    sources = (host, *hr.hosts()[host].get("reads", []))
    return (project / ".agents" / "skills" / skill / "host-hook.json").is_file() and any(
        wired(project, source, event) for source in sources
    )


def run_one(hook: Hook, raw: str, adapter: str, files: list[str] | None) -> tuple[str, str]:
    """執行一個技能掛鉤，回傳（pass｜block｜warn, 訊息）。"""
    script = SKILLS / hook.skill / "scripts" / "hook.py"
    command = [hr.uv(), "run", "--quiet", "--no-project", str(script), "--adapter", adapter, *hook.args]
    if files is not None:
        command += ["--files", *files]
    limit = min(hook.timeout, TIMEOUT - MARGIN)
    try:
        done = subprocess.run(
            command, input=raw, capture_output=True, encoding="utf-8", errors="replace", timeout=limit, check=False,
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
    """每個技能挑一個掛鉤代表它的檔案檢查：有編輯後掛鉤就用它的參數，否則用收尾的。"""
    picked: dict[str, Hook] = {}
    for hook in hooks:
        edits = hook.event == "post_tool" and hook.tool == "edit"
        if not (edits or hook.event == "stop") or not switches.on(hook):
            continue
        if edits or hook.skill not in picked:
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


def check_one(hook: Hook, files: list[str]) -> tuple[str, bool, str]:
    """回傳（技能, 是否通過, 沒通過時的輸出）。"""
    script = SKILLS / hook.skill / "scripts" / "hook.py"
    command = [hr.uv(), "run", "--quiet", "--no-project", str(script), "--adapter", "plain", *hook.args]
    env = {k: v for k, v in os.environ.items() if k != hr.REPORT_ENV} | hr.UTF8_CHILD
    passed, outputs = True, []
    for batch in batches(files):
        try:
            done = subprocess.run(
                [*command, "--files", *batch], cwd=ROOT, capture_output=True,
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
    with ThreadPoolExecutor(len(todo)) as pool:
        results = list(pool.map(lambda h: check_one(h, files), todo))
    for skill, passed, output in results:
        print(f"{'✓' if passed else '✗'} {skill}")
        if not passed:
            print("\n".join(f"    {line}" for line in output.splitlines()))
    return 0 if all(passed for _, passed, _ in results) else 1


# ── 安裝 ──────────────────────────────────────────────────────────────────


def section_of(data: dict, host: dict) -> dict:
    """設定檔裡放「事件 → 清單」的物件。"""
    found = data.get(host["section"])
    return found if isinstance(found, dict) else {}


def is_dispatcher(handler: object) -> bool:
    return isinstance(handler, dict) and f"{NAME}/scripts/hook.py" in str(handler.get("command", ""))


def remove_dispatcher(data: dict, host: dict) -> bool:
    """拿掉派發器自己的 handler，和因此清空的群組與事件；其他內容不動。回傳原本有沒有接。"""
    section, removed = section_of(data, host), False
    for event, entries in list(section.items()):
        if not isinstance(entries, list):
            continue
        rest, hit = [], False
        for entry in entries:
            nested = entry.get("hooks") if isinstance(entry, dict) else None
            if is_dispatcher(entry):
                hit = True
                continue
            if isinstance(nested, list) and any(map(is_dispatcher, nested)):
                hit = True
                entry["hooks"] = [h for h in nested if not is_dispatcher(h)]
                if not entry["hooks"]:
                    continue
            rest.append(entry)
        if not hit:
            continue
        removed = True
        if rest:
            section[event] = rest
        else:
            del section[event]
    if removed and host["section"] == NAME and not section:
        del data[NAME]
    return removed


def add_dispatcher(data: dict, name: str, event: str, tools: list[str]) -> None:
    """把派發器接到 `name` 宿主的 `event`；`tools` 是啟用的技能用到的工具種類。"""
    host = hr.hosts()[name]
    where = '"$HOME"/.agents/skills' if user_layer() else host.get("skills") or f'"${host.get("project_dir")}"/.agents/skills'
    script = f"{where}/{NAME}/scripts/hook.py"
    handler = {
        "type": "command",
        "command": f"uv run --quiet --no-project {script} --adapter {host['adapter']} --host {name} --event {event}",
        "timeout": TIMEOUT * (1000 if host.get("timeout_unit") == "ms" else 1),
    }
    for key, value in host.get("root", {}).items():
        data.setdefault(key, value)
    entries = data.setdefault(host["section"], {}).setdefault(host["events"][event], [])
    if event in host.get("flat", []):
        entries.append(handler)
        return
    names = host.get("matcher", host["tools"])
    matcher = {"matcher": "|".join(n for t in tools for n in names[t])} if tools else {}
    entries.append({**matcher, "hooks": [handler]})


class Unreadable(Exception):
    """宿主的設定檔讀不了。"""


def layer_hosts(user: bool) -> dict[str, dict]:
    """這一層能接線的宿主；使用者層只有宣告了 `user` 的。"""
    return {name: h for name, h in hr.hosts().items() if h.get("user") or not user}


def rewire(
    hosts: dict[str, dict], hooks: list[Hook], switches: Switches, extra: str | None = None
) -> tuple[dict[str, dict], dict[str, str], set[str], list[str]]:
    """照目前啟用的技能重寫派發器的接線，不寫檔。

    回傳（宿主 → 重寫後的設定檔內容, 宿主 → 原內容的指紋, 原本就接著的宿主, 使用者自己關掉而沒動的宿主）。
    `extra`：原本沒接也新接這個宿主；一個都沒接時，接上只讀自己設定檔的那幾個（讀別人設定檔的，接了 claude 就會執行）。
    """
    files: dict[str, dict] = {}
    for name, host in hosts.items():
        path = ROOT / host["file"]
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("最上層須是物件")
        except (OSError, ValueError) as e:
            raise Unreadable(f"{host['file']} 讀不了，什麼都沒改：{e}") from e
        files[name] = data
    before = {name: json.dumps(data, sort_keys=True) for name, data in files.items()}

    off = {name for name, data in files.items() if section_of(data, hosts[name]).get("enabled", True) is False}
    # 已接的整條重寫，讓事件、matcher 與時限跟上目前的技能
    present = {name for name, data in files.items() if name not in off and remove_dispatcher(data, hosts[name])}
    targets = present | ({extra} if extra else set())
    targets = targets or {name for name, host in hosts.items() if not host.get("reads")}
    for name in (n for n in hosts if n in targets and n not in off):
        data = files.setdefault(name, {})
        for event in hosts[name]["events"]:
            if enabled := [h for h in hooks if h.event == event and switches.on(h, name)]:
                add_dispatcher(data, name, event, [t for t in TOOLS if any(h.tool == t for h in enabled)])
    return files, before, present, [n for n in hosts if n in targets and n in off]


def install(args: argparse.Namespace) -> int:
    layer = "使用者層" if user_layer() else "專案層"
    if SKILLS.parts[-2:] != (".agents", "skills") or user_layer() != args.user:
        print(
            f"這份派發器在 {SKILLS}（{layer}）。專案層要裝在專案的 .agents/skills/；使用者層裝在 ~/.agents/skills/ 並加 --user",
            file=sys.stderr,
        )
        return 2
    hooks, broken = declared()
    if broken:
        print("\n".join(broken), file=sys.stderr)
        return 2
    switches = Switches.load()
    switches.remind()
    hosts = layer_hosts(args.user)
    if args.host and args.host not in hosts:
        print(f"{args.host} 不支援使用者層", file=sys.stderr)
        return 2
    try:
        files, before, _, skipped = rewire(hosts, hooks, switches, args.host)
    except Unreadable as e:
        print(e, file=sys.stderr)
        return 2
    for name in skipped:
        print(f"{name} 的 {NAME} 設了 enabled: false，沒有改")

    changed = False
    for name, data in files.items():
        if json.dumps(data, sort_keys=True) == before.get(name):
            continue
        path = ROOT / hosts[name]["file"]
        drop = path.stem == NAME and data in ({}, {"hooks": {}})  # 整個檔只放派發器，空了就刪
        if name not in before and (drop or not data):
            continue
        changed = True
        print(f"{'刪除' if drop else '寫入'} {hosts[name]['file']}")
        if args.dry_run:
            continue
        if drop:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not changed:
        print("已是最新")
    return 0


def status() -> int:
    hooks, broken = declared()
    switches = Switches.load()
    switches.remind()
    for hook in hooks:
        off = [name for name in hr.hosts() if not switches.on(hook, name)]
        state = "啟用" if not off else "停用" if len(off) == len(hr.hosts()) else f"停用於 {', '.join(off)}"
        print(f"{hook.skill}\t{hook.event}\t{' '.join(hook.files) or '*'}\t{state}")
    for skill, extra in switches.args.items():
        print(f"{skill}\t專案參數\t{' '.join(extra)}")
    hosts = layer_hosts(user_layer())
    unwired = set()
    for name, host in hosts.items():
        have = {event for event in host["events"] if wired(ROOT, name, event)}
        need = {h.event for h in hooks if h.event in host["events"] and switches.on(h, name)}
        if have and need - have:
            unwired.add(name)
            print(f"{name} 還沒接 {', '.join(sorted(need - have))}：再跑一次 --install")
    try:  # 宣告壞掉時 --install 不會動手，接線新舊無從比
        files, before, present, _ = ({}, {}, set(), []) if broken else rewire(hosts, hooks, switches)
    except Unreadable as e:
        print(e, file=sys.stderr)
        return 2
    for name in (n for n in hosts if n in present - unwired and json.dumps(files[n], sort_keys=True) != before[n]):
        print(f"{hosts[name]['file']} 的接線不是最新（工具名、時限或事件和目前的技能不同）：再跑一次 --install")
    problems = [*broken, *switches.missing()]
    for line in problems:
        print(line, file=sys.stderr)
    return 1 if problems else 0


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
