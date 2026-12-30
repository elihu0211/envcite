"""派發器在各宿主設定檔裡的接線：判斷有沒有接、`--install` 重寫、`--status` 比對。只改派發器自己那一條。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import _hook_runtime as hr
from manifest import (
    NAME,
    ROOT,
    SKILLS,
    TIMEOUT,
    TOOLS,
    Hook,
    Switches,
    declared,
    user_layer,
)


def wired(root: Path, host: str, event: str) -> bool:
    """`root` 裡這個宿主自己的設定檔有沒有接這個事件的派發器。"""
    try:
        return f"--host {host} --event {event}" in (root / hr.hosts()[host]["file"]).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return False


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
                raise ValueError("最上層須是物件")  # noqa: TRY004 呼叫端統一接 ValueError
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
