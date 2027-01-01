"""技能掛鉤的宣告與專案開關：格式、解析與讀取。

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
`args`（技能 → 參數清單）附加在那個技能的參數後面；
`exclude`（技能 → 樣式清單，相對專案根）讓那個技能不檢查符合的檔案。`args` 列到的技能同時是必須在場的宣告，找不到時 `--check` 失敗。
"""

from __future__ import annotations

import fnmatch
import json
import sys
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
        raise ValueError("opt_in 須為 true 或 false")  # noqa: TRY004 呼叫端統一接 ValueError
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
            update = f"npx skills update {skill}"
            how = f"{update} -g" if user_layer() else f"在另開的 worktree 跑 {update}，經 PR 併入"
            broken.append(f"{skill}/host-hook.json 用不了：{e}。更新這個技能：{how}")
    return found, broken


@dataclass
class Switches:
    """`.agents/dispatch-hooks.json`：哪些掛鉤停用、哪些 opt_in 的技能啟用、專案另外帶什麼參數。"""

    skip: list[str] = field(default_factory=list)
    enable: list[str] = field(default_factory=list)
    args: dict[str, list[str]] = field(default_factory=dict)
    exclude: dict[str, list[str]] = field(default_factory=dict)
    unknown: tuple[str, ...] = ()  # 不認得的鍵：不影響分派，只提醒

    @classmethod
    def load(cls) -> Switches:
        if not CONFIG.is_file():
            return cls()
        data = json.loads(CONFIG.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("最上層須是物件")  # noqa: TRY004 呼叫端統一接 ValueError
        lists = {key: data.pop(key) for key in ("skip", "enable") if key in data}
        tables = {key: data.pop(key, {}) for key in ("args", "exclude")}
        if bad := [key for key, value in tables.items() if not isinstance(value, dict)]:
            raise ValueError(f"{bad[0]} 須是物件（技能 → 字串清單）")
        nested = ((f"{key}.{k}", v) for key, table in tables.items() for k, v in table.items())
        for key, value in [*lists.items(), *nested]:
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ValueError(f"{key} 須為字串清單")
        return cls(**lists, **tables, unknown=tuple(data))

    def remind(self) -> None:
        if self.unknown:
            print(f"{CONFIG.name} 有不認得的鍵，沒有作用：{', '.join(self.unknown)}（可用 skip、enable、args、exclude）", file=sys.stderr)

    def missing(self) -> list[str]:
        """`args` 列到卻不在場的技能。不回報的話，那項檢查和它的參數會默默消失。"""
        return [
            f"{CONFIG.name} 的 args 列了 {name}，但找不到這個技能的掛鉤（沒裝、改名或打錯字）"
            for name in self.args
            if not (SKILLS / name / "host-hook.json").is_file()
        ]

    def apply(self, hook: Hook) -> Hook:
        return replace(hook, args=(*hook.args, *self.args.get(hook.skill, ())))

    def keep(self, skill: str, files: list[str]) -> list[str]:
        """拿掉專案替這個技能排除的檔案；`files` 是相對專案根、以 `/` 分隔的路徑。"""
        globs = self.exclude.get(skill, ())
        return [name for name in files if not any(fnmatch.fnmatchcase(name, g) for g in globs)]

    def on(self, hook: Hook, *hosts: str) -> bool:
        if hook.opt_in and hook.skill not in self.enable:
            return False
        event = f"{hook.skill}:{hook.event}"
        return not any(key in self.skip for key in (hook.skill, event, *(f"{event}:{h}" for h in hosts)))
