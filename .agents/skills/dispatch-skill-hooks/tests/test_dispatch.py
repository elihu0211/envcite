"""派發器：分派、合併各宿主結果、接線。用假技能（同樣經 _hook_runtime 輸出）實跑。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import _hook_runtime as hr

NAME = "dispatch-skill-hooks"
STUB = """\
import argparse, sys
from pathlib import Path
import _hook_runtime as hr

ap = argparse.ArgumentParser()
ap.add_argument("--stop", action="store_true")
ap.add_argument("--strict", action="store_true")
hr.add_host_args(ap)
argv = sys.argv[1:]
args = ap.parse_args(argv[: argv.index("--")] if "--" in argv else argv)  # `--` 之後的留給檢查腳本
ctx = hr.read_context(adapter=args.adapter, event="stop" if args.stop else "post_tool", cli_files=args.files)
here = Path(__file__).resolve().parents[1]
with (here / "ran.log").open("a", encoding="utf-8") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
if args.stop or any("bad" in f.name for f in ctx.files):
    raise SystemExit(hr.emit_fail(ctx, here.name + " 不合格"))
raise SystemExit(hr.emit_pass(ctx, here.name + " 通過"))
"""


def declare(skill: Path, hooks: list[dict], **top) -> None:
    (skill / "host-hook.json").write_text(json.dumps({**top, "hooks": hooks}), encoding="utf-8")


def add_skill(root: Path, name: str, files: list[str], **top) -> Path:
    scripts = root / ".agents" / "skills" / name / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "hook.py").write_text(STUB, encoding="utf-8")
    for part in ("_hook_runtime.py", "_hook_runtime.toml"):
        shutil.copy(SCRIPTS / part, scripts)
    declare(scripts.parent, [{"event": "post_tool", "tool": "edit", "files": files}, {"event": "stop", "args": ["--stop"]}], **top)
    return scripts.parent


@pytest.fixture
def project(tmp_path: Path) -> Path:
    shutil.copytree(SCRIPTS, tmp_path / ".agents" / "skills" / NAME / "scripts")
    add_skill(tmp_path, "alpha", ["*.yml"])
    add_skill(tmp_path, "beta", ["*.yml", "*.md"])
    return tmp_path


def switches(root: Path, **lists) -> None:
    (root / ".agents" / "dispatch-hooks.json").write_text(json.dumps(lists), encoding="utf-8")


def load_switches(root: Path) -> dict:
    return json.loads((root / ".agents" / "dispatch-hooks.json").read_text(encoding="utf-8"))


UV_DIRS = {
    key: subprocess.run(["uv", sub, "dir"], capture_output=True, encoding="utf-8", check=True).stdout.strip()
    for key, sub in (("UV_CACHE_DIR", "cache"), ("UV_PYTHON_INSTALL_DIR", "python"))
}


def call(root: Path, *args: str, payload: dict | None = None, **extra) -> subprocess.CompletedProcess[str]:
    """跑 `root` 裡的派發器；家目錄換成暫存目錄，測試不碰使用者的設定。"""
    env = {k: v for k, v in os.environ.items() if k not in hr.host_env()}
    env |= {"HOME": str(root / "home"), **UV_DIRS, **extra}
    env["USERPROFILE"] = env["HOME"]  # Windows 的 Path.home() 讀這個
    return subprocess.run(
        [sys.executable, str(root / ".agents" / "skills" / NAME / "scripts" / "hook.py"), *args],
        input=json.dumps(payload) if payload is not None else "",
        cwd=root, env=env, capture_output=True, encoding="utf-8", check=False, timeout=120,
    )


def edit(root: Path, name: str, tool: str = "Write") -> dict:
    return {"tool_name": tool, "tool_input": {"file_path": str(root / name)}, "cwd": str(root)}


def ran(root: Path, skill: str) -> list[str]:
    log = root / ".agents" / "skills" / skill / "ran.log"
    return log.read_text(encoding="utf-8").splitlines() if log.is_file() else []


def test_unrelated_file_starts_no_skill_hook(project):
    done = call(project, "--adapter", "claude", payload=edit(project, "a.py"))
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert not ran(project, "alpha") and not ran(project, "beta")


def test_only_matching_skills_run_and_notes_are_merged(project):
    done = call(project, "--adapter", "claude", payload=edit(project, "a.yml"))
    note = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
    assert done.returncode == 0 and "alpha 通過" in note and "beta 通過" in note
    call(project, "--adapter", "claude", payload=edit(project, "a.md"))
    assert (len(ran(project, "alpha")), len(ran(project, "beta"))) == (1, 2)


def test_other_tools_are_ignored(project):
    call(project, "--adapter", "claude", payload=edit(project, "a.yml", tool="Read"))
    assert not ran(project, "alpha")


def test_every_block_reaches_the_agent(project):
    done = call(project, "--adapter", "claude", payload=edit(project, "bad.yml"))
    assert done.returncode == 2 and "alpha 不合格" in done.stderr and "beta 不合格" in done.stderr


def test_gemini_block_uses_its_own_protocol(project):
    done = call(project, "--adapter", "gemini", payload=edit(project, "bad.md", tool="write_file"))
    answer = json.loads(done.stdout)
    assert done.returncode == 0 and answer["decision"] == "deny" and "beta 不合格" in answer["reason"]


def test_stop_blocks_once(project):
    first = call(project, "--adapter", "claude", "--event", "stop", payload={"cwd": str(project)})
    assert first.returncode == 2 and "alpha 不合格" in first.stderr
    again = call(project, "--adapter", "claude", "--event", "stop", payload={"cwd": str(project), "stop_hook_active": True})
    assert again.returncode == 0 and "alpha 不合格" in json.loads(again.stdout)["systemMessage"]


def test_skip_list_by_event_and_host(project):
    switches(project, skip=["beta:stop", "alpha:post_tool:grok"])
    call(project, "--adapter", "claude", "--event", "stop", payload={"cwd": str(project)})
    assert ran(project, "alpha") and not ran(project, "beta")
    call(project, "--adapter", "claude", "--host", "grok", payload=edit(project, "a.yml"))
    assert len(ran(project, "alpha")) == 1 and len(ran(project, "beta")) == 1


def test_opt_in_skill_runs_only_when_enabled(project):
    add_skill(project, "gamma", ["*.yml"], opt_in=True)
    call(project, "--adapter", "claude", payload=edit(project, "a.yml"))
    assert ran(project, "alpha") and not ran(project, "gamma")
    switches(project, enable=["gamma"])
    call(project, "--adapter", "claude", payload=edit(project, "a.yml"))
    assert ran(project, "gamma")


def test_unknown_switch_keys_are_only_reported(project):
    switches(project, _comment="為什麼停用 beta", skip=["beta"])
    call(project, "--adapter", "claude", payload=edit(project, "a.yml"))
    assert ran(project, "alpha") and not ran(project, "beta")
    assert "_comment" in call(project, "--status").stderr


def test_malformed_switches_stop_dispatching(project):
    switches(project, skip="beta")
    done = call(project, "--adapter", "claude", payload=edit(project, "bad.yml"))
    assert done.returncode == 0 and "skip 須為字串清單" in json.loads(done.stdout)["systemMessage"]
    assert call(project, "--install").returncode == 2


def test_crashing_hook_warns_without_blocking(project):
    (project / ".agents/skills/alpha/scripts/hook.py").write_text("raise SystemExit('壞掉了')", encoding="utf-8")
    done = call(project, "--adapter", "claude", payload=edit(project, "a.yml"))
    answer = json.loads(done.stdout)
    assert done.returncode == 0 and "alpha" in answer["systemMessage"] and "壞掉了" in answer["systemMessage"]
    assert "beta 通過" in answer["hookSpecificOutput"]["additionalContext"]


def test_hook_over_its_own_timeout_is_reported(project):
    alpha = project / ".agents/skills/alpha"
    (alpha / "scripts/hook.py").write_text("import time; time.sleep(30)", encoding="utf-8")
    declare(alpha, [{"event": "post_tool", "tool": "edit", "timeout_seconds": 1}])
    done = call(project, "--adapter", "claude", payload=edit(project, "a.yml"))
    assert done.returncode == 0 and "alpha 的掛鉤超過 1 秒" in done.stdout


def budget_of(project: Path, *args: str, **extra) -> float:
    """假技能 alpha（宣告時限 90 秒）改成記下 budget() 拿到幾秒，照 args 跑一次後回傳那個數字。"""
    alpha = project / ".agents/skills/alpha"
    (alpha / "scripts/hook.py").write_text(
        "import _hook_runtime as hr\n"
        "from pathlib import Path\n"
        "Path(__file__).with_name('budget.log').write_text(str(hr.budget()), encoding='utf-8')\n"
        "raise SystemExit(hr.emit_pass(hr.read_context()))\n",
        encoding="utf-8",
    )
    declare(alpha, [{"event": "post_tool", "tool": "edit", "timeout_seconds": 90}])
    assert call(project, *args, **extra).returncode == 0
    return float((alpha / "scripts/budget.log").read_text(encoding="utf-8"))


def test_skill_hook_learns_its_time_limit_from_the_declaration(project):
    """時限只宣告在 host-hook.json：技能的 hook.py 用 budget() 取得，不必自己再寫一個比它短的數字。"""
    left = budget_of(project, "--adapter", "claude", payload=edit(project, "a.yml"))
    assert 90 - hr.GRACE - 30 < left <= 90 - hr.GRACE


def test_full_check_gives_each_hook_the_upper_limit(project):
    """全量檢查一次查很多檔案，不照編輯後的時限：每批給到派發器的上限。"""
    left = budget_of(project, "--check", "--files", "a.yml")
    assert 600 - hr.GRACE - 30 < left <= 600 - hr.GRACE


@pytest.mark.parametrize(
    ("spec", "why"),
    [
        ({"event": "post_tool", "matcher": "Edit"}, "matcher"),
        ({"event": "post_tool"}, "tool"),
        ({"event": "stop", "tool": "edit"}, "tool"),
        ({"event": "pre_tool", "tool": "shell", "files": ["*.sh"]}, "files"),
        ({"event": "post_tool", "tool": "edit", "timeout": {"claude": 300}}, "timeout"),
        ({"event": "post_tool", "tool": "edit", "timeout_seconds": 601}, "timeout_seconds"),
        ({"event": "stop", "retired_args": []}, "retired_args"),
        ({"event": "post_tool", "tool": "edit", "files": "*.yml"}, "files"),
        ({"event": "after_edit"}, "event"),
    ],
)
def test_bad_declaration_is_named_and_the_rest_still_run(project, spec, why):
    declare(project / ".agents/skills/alpha", [spec])
    done = call(project, "--adapter", "claude", payload=edit(project, "a.yml"))
    warning = json.loads(done.stdout)["systemMessage"]
    assert "alpha/host-hook.json" in warning and why in warning and ran(project, "beta")
    assert call(project, "--status").returncode == 1
    assert call(project, "--install").returncode == 2 and not (project / ".claude").exists()


def test_plain_mode_checks_given_files(project):
    done = call(project, "--adapter", "plain", "--files", str(project / "bad.md"))
    assert done.returncode == 1 and "beta 不合格" in done.stderr


def grok_edit(root: Path, name: str, tool: str = "search_replace") -> dict:
    """Grok Build 的輸入：camelCase 欄位外加 Claude 拼法的別名，工具名是它自己的。"""
    payload = edit(root, name, tool=tool)
    return {
        **payload,
        "hookEventName": "post_tool_use",
        "hook_event_name": "PostToolUse",
        "workspaceRoot": str(root),
        "toolName": tool,
        "toolInput": payload["tool_input"],
    }


@pytest.mark.parametrize("tool", ["search_replace", "write"])
def test_grok_tool_names_count_as_edits(project, tool):
    done = call(project, "--adapter", "claude", "--host", "grok", payload=grok_edit(project, "bad.yml", tool))
    assert done.returncode == 2 and "alpha 不合格" in done.stderr
    call(project, "--adapter", "claude", "--host", "grok", payload=grok_edit(project, "a.yml", "read_file"))
    assert len(ran(project, "alpha")) == 1


def test_claude_wiring_stands_down_when_grok_has_its_own(project):
    wiring = project / ".grok" / "hooks" / f"{NAME}.json"
    wiring.parent.mkdir(parents=True)
    wiring.write_text('{"command": "hook.py --adapter claude --host grok --event post_tool"}', encoding="utf-8")
    claude = ("--adapter", "claude", "--host", "claude")
    done = call(project, *claude, "--event", "post_tool", payload=grok_edit(project, "a.yml"))
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "") and not ran(project, "alpha")
    call(project, "--adapter", "claude", "--host", "grok", "--event", "post_tool", payload=grok_edit(project, "a.yml"))
    assert len(ran(project, "alpha")) == 1
    # Claude Code 自己的輸入照跑；Grok 那邊沒接的事件也由這一條跑
    call(project, *claude, "--event", "post_tool", payload=edit(project, "a.yml"))
    assert len(ran(project, "alpha")) == 2
    stop = {**grok_edit(project, "a.yml"), "hookEventName": "stop"}
    assert call(project, *claude, "--event", "stop", payload=stop).returncode == 2


@pytest.mark.parametrize(("reason", "runs"), [("end_turn", 1), ("shutdown", 0), ("channel_closed", 0)])
def test_grok_session_end_stop_runs_nothing(project, reason, runs):
    stop = {"cwd": str(project), "hookEventName": "stop", "hook_event_name": "Stop", "workspaceRoot": str(project), "reason": reason}
    done = call(project, "--adapter", "claude", "--host", "claude", "--event", "stop", payload=stop)
    assert len(ran(project, "alpha")) == runs
    if not runs:
        assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


def test_grok_skip_applies_to_the_claude_wiring(project):
    switches(project, skip=["alpha:post_tool:grok"])
    call(project, "--adapter", "claude", "--host", "claude", payload=grok_edit(project, "a.yml"))
    assert not ran(project, "alpha") and ran(project, "beta")


def test_desktop_grok_runs_one_of_its_two_wirings(project):
    """桌面版自己的接線在 .cursor/hooks.json，也會執行 .claude/settings.json 的。"""
    payload = {**edit(project, "a.yml"), "cursor_version": "3.0", "conversation_id": "c1"}
    call(project, "--adapter", "claude", "--host", "claude", payload=payload)
    assert len(ran(project, "alpha")) == 1
    assert call(project, "--install", "--host", "cursor").returncode == 0
    call(project, "--adapter", "claude", "--host", "claude", "--event", "post_tool", payload=payload)
    assert len(ran(project, "alpha")) == 1
    call(project, "--adapter", "cursor", "--host", "cursor", "--event", "post_tool", payload=payload)
    assert len(ran(project, "alpha")) == 2


def test_antigravity_block_replaces_the_tool_result(project):
    args = {"name": "write_file", "args": {"Path": "bad.md", "Content": "x"}}
    payload = {"conversationId": "c1", "workspacePaths": [str(project)], "cwd": str(project), "toolCall": args}
    done = call(project, "--adapter", "antigravity", "--host", "antigravity", payload=payload)
    assert done.returncode == 0 and "beta 不合格" in json.loads(done.stdout)["overwriteResult"]


def commands(path: Path) -> list[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [h["command"] for groups in data["hooks"].values() for g in groups for h in g.get("hooks", [g])]


def test_fresh_install_wires_every_host_that_reads_only_its_own_file(project):
    assert call(project, "--install").returncode == 0
    wired = sorted(p.relative_to(project).as_posix() for p in project.rglob("*") if p.is_file() and ".agents/skills" not in p.as_posix())
    assert wired == [".agents/hooks.json", ".claude/settings.json", ".gemini/settings.json"]
    claude = json.loads((project / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"]
    assert claude["PostToolUse"][0]["matcher"] == "Edit|Write" and "matcher" not in claude["Stop"][0]
    assert claude["Stop"][0]["hooks"][0]["timeout"] == 600
    gemini = json.loads((project / ".gemini/settings.json").read_text(encoding="utf-8"))["hooks"]
    assert gemini["AfterTool"][0]["matcher"] == "write_file|replace" and gemini["AfterAgent"][0]["hooks"][0]["timeout"] == 600_000
    # Antigravity：最上層是掛鉤名稱，Stop 不包群組，指令從 .agents/ 起算
    agy = json.loads((project / ".agents/hooks.json").read_text(encoding="utf-8"))[NAME]
    assert agy["PostToolUse"][0]["matcher"] == "write_file|edit_file"
    script = agy["Stop"][0]["command"].split()[4]
    assert (project / ".agents" / script).is_file()
    assert "已是最新" in call(project, "--install").stdout


def test_status_points_out_wiring_written_by_an_older_version(project):
    """舊版寫進去的工具名（宿主已經沒有的）或時限，--status 要指得出來；重裝後不再提。"""
    call(project, "--install", "--host", "claude")
    assert "不是最新" not in call(project, "--status").stdout
    path = project / ".claude/settings.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["hooks"]["PostToolUse"][0]["matcher"] = "Edit|Write|MultiEdit"
    path.write_text(json.dumps(data), encoding="utf-8")
    report = call(project, "--status")
    assert report.returncode == 0 and ".claude/settings.json 的接線不是最新" in report.stdout
    assert json.loads(path.read_text(encoding="utf-8")) == data  # 只回報，不動檔案
    call(project, "--install")
    assert "不是最新" not in call(project, "--status").stdout and not (project / ".gemini").exists()


def test_host_option_adds_one_host(project):
    call(project, "--install", "--host", "claude")
    assert not (project / ".gemini").exists()
    call(project, "--install", "--host", "grok")
    assert (project / f".grok/hooks/{NAME}.json").is_file() and not (project / ".gemini").exists()


@pytest.mark.skipif(shutil.which("sh") is None, reason="沒有 sh（Windows 要有 Git Bash）")
def test_installed_command_runs_as_written(project):
    call(project, "--install", "--host", "claude")
    command = next(c for c in commands(project / ".claude/settings.json") if "post_tool" in c)
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(project)}
    done = subprocess.run(
        ["sh", "-c", command], input=json.dumps(edit(project, "bad.yml")), env=env, cwd="/", capture_output=True, encoding="utf-8", check=False
    )
    assert done.returncode == 2 and "alpha 不合格" in done.stderr


def test_install_touches_only_its_own_handlers(project):
    """使用者自己的掛鉤（包括直接呼叫某個技能的）一條都不動。"""
    mine = "uv run --quiet .agents/skills/alpha/scripts/hook.py --adapter claude"
    handlers = [{"type": "command", "command": mine}, {"type": "command", "command": "make lint"}]
    configs = {
        ".claude/settings.json": {"$schema": "x", "hooks": {"PostToolUse": [{"matcher": "Edit", "hooks": handlers}]}},
        ".cursor/hooks.json": {"version": 1, "hooks": {"afterFileEdit": [{"command": "make fmt"}]}},
        ".agents/hooks.json": {"mine": {"Stop": [{"command": "make test"}]}},
    }
    for rel, data in configs.items():
        (project / rel).parent.mkdir(exist_ok=True)
        (project / rel).write_text(json.dumps(data), encoding="utf-8")
    assert call(project, "--install").returncode == 0
    claude = commands(project / ".claude/settings.json")
    assert claude[:2] == [mine, "make lint"] and len(claude) == 4 and all(NAME in c for c in claude[2:])
    assert commands(project / ".cursor/hooks.json") == ["make fmt"]  # 讀得到 Claude 的，不主動接
    agy = json.loads((project / ".agents/hooks.json").read_text(encoding="utf-8"))
    assert agy["mine"] == configs[".agents/hooks.json"]["mine"] and NAME in agy
    assert not (project / ".agents/dispatch-hooks.json").exists()
    assert "已是最新" in call(project, "--install").stdout


def test_reinstall_follows_the_enabled_skills(project):
    for host in ("claude", "grok", "antigravity"):
        assert call(project, "--install", "--host", host).returncode == 0
    switches(project, skip=["alpha", "beta"])
    preview = call(project, "--install", "--dry-run")
    assert "刪除 .grok/hooks" in preview.stdout and (project / f".grok/hooks/{NAME}.json").is_file()
    assert call(project, "--install").returncode == 0
    assert not (project / f".grok/hooks/{NAME}.json").exists()
    assert json.loads((project / ".claude/settings.json").read_text(encoding="utf-8")) == {"hooks": {}}
    assert json.loads((project / ".agents/hooks.json").read_text(encoding="utf-8")) == {}


def test_a_dispatcher_switched_off_by_the_user_is_left_alone(project):
    call(project, "--install", "--host", "antigravity")
    path = project / ".agents/hooks.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data[NAME]["enabled"] = False
    path.write_text(json.dumps(data), encoding="utf-8")
    assert "enabled: false" in call(project, "--install", "--host", "antigravity").stdout
    assert json.loads(path.read_text(encoding="utf-8")) == data


def test_new_skill_needs_no_wiring_change(project):
    call(project, "--install")
    settings = (project / ".claude/settings.json").read_bytes()
    add_skill(project, "delta", ["*.csv"])
    call(project, "--adapter", "claude", payload=edit(project, "a.csv"))
    assert ran(project, "delta") and (project / ".claude/settings.json").read_bytes() == settings


def test_unreadable_settings_change_nothing(project):
    (project / ".gemini").mkdir()
    (project / ".gemini/settings.json").write_text("{", encoding="utf-8")
    done = call(project, "--install")
    assert done.returncode == 2 and ".gemini/settings.json" in done.stderr and not (project / ".claude").exists()


def test_linked_dispatcher_serves_the_project_that_links_it(project):
    """逐技能軟連結時，技能目錄從連結所在的專案算，不從連結指到的本體算。"""
    link = project / ".agents" / "skills" / NAME
    body = project / "elsewhere" / NAME
    body.parent.mkdir()
    link.rename(body)
    link.symlink_to(body, target_is_directory=True)
    call(project, "--adapter", "claude", payload=edit(project, "a.yml"))
    assert ran(project, "alpha")


def test_user_layer_runs_only_what_declares_user_args(tmp_path):
    home, project = tmp_path / "home", tmp_path / "home" / "work"
    shutil.copytree(SCRIPTS, home / ".agents/skills" / NAME / "scripts")
    add_skill(home, "alpha", ["*.yml"])
    declare(add_skill(home, "beta", ["*.yml"]), [{"event": "post_tool", "tool": "edit", "args": ["--strict"], "user_args": []}])
    at_home = {"HOME": str(home)}
    assert call(home, "--install", **at_home).returncode == 2  # 沒說要裝到使用者層就不動家目錄
    assert call(home, "--install", "--user", **at_home).returncode == 0
    (command,) = commands(home / ".claude/settings.json")
    assert '"$HOME"/.agents/skills' in command and command.endswith("--host claude --event post_tool")
    assert not (home / ".gemini").exists()

    claude = ("--adapter", "claude", "--host", "claude", "--event", "post_tool")
    project.mkdir()
    call(home, *claude, payload=edit(project, "a.yml"), CLAUDE_PROJECT_DIR=str(project), **at_home)
    assert ran(home, "beta") == ["--adapter claude"] and not ran(home, "alpha")
    # 專案自己的派發器已經負責 beta：使用者層不再跑一次
    shutil.copytree(SCRIPTS, project / ".agents/skills" / NAME / "scripts")
    add_skill(project, "beta", ["*.yml"])
    assert call(project, "--install", "--host", "claude", **at_home).returncode == 0
    call(home, *claude, payload=edit(project, "a.yml"), CLAUDE_PROJECT_DIR=str(project), **at_home)
    assert len(ran(home, "beta")) == 1


# ── 專案參數與全量檢查 ────────────────────────────────────────────────────


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root, check=True, capture_output=True)


def test_project_args_reach_the_hook(project):
    switches(project, args={"alpha": ["--strict"]})
    call(project, "--adapter", "claude", payload=edit(project, "a.yml"))
    assert "--strict" in ran(project, "alpha")[0] and "--strict" not in ran(project, "beta")[0]


def test_project_args_after_a_double_dash_leave_the_files_to_the_hook(project):
    """`--` 之後的參數歸技能的檢查腳本；檔案清單跟著被切過去的話，沒有檔案可查就變成假通過。"""
    switches(project, args={"alpha": ["--", "--mode", "latex"]})
    checked = call(project, "--check", "--only", "alpha", "--files", "bad.yml")
    assert checked.returncode == 1 and "✗ alpha" in checked.stdout, checked.stdout + checked.stderr
    assert "alpha 不合格" in call(project, "--adapter", "plain", "--files", "bad.yml").stderr
    assert all(line.endswith("-- --mode latex") for line in ran(project, "alpha"))


def test_project_args_missing_the_double_dash_fail_the_check(project):
    """放在 --files 後面的話會被當成檔名，打錯的參數就默默通過。"""
    switches(project, args={"alpha": ["latex"]})
    checked = call(project, "--check", "--only", "alpha", "--files", "a.yml")
    assert checked.returncode == 1 and "unrecognized arguments: latex" in checked.stdout, checked.stdout + checked.stderr


def test_args_for_a_missing_skill_are_reported_and_fail_the_check(project):
    switches(project, args={"gone": []})
    done = call(project, "--adapter", "claude", payload=edit(project, "a.yml"))
    assert done.returncode == 0 and "gone" in done.stdout
    checked = call(project, "--check", "--files", "a.yml")
    assert checked.returncode == 1 and "gone" in checked.stderr and not ran(project, "beta")[1:]
    assert call(project, "--status").returncode == 1


def test_check_runs_each_skill_once_with_its_edit_or_stop_args(project):
    declare(project / ".agents" / "skills" / "beta", [{"event": "stop", "args": ["--strict"]}])
    switches(project, args={"alpha": ["--strict"]})
    done = call(project, "--check", "--files", "a.py")
    assert done.returncode == 0 and "✓ alpha" in done.stdout and "✓ beta" in done.stdout, done.stdout + done.stderr
    assert ran(project, "alpha") == ["--adapter plain --strict --files a.py"]
    assert ran(project, "beta") == ["--adapter plain --strict --files a.py"]


def test_check_fails_when_any_skill_fails(project):
    done = call(project, "--check", "--files", "bad.yml")
    assert done.returncode == 1 and "✗ alpha" in done.stdout and "alpha 不合格" in done.stdout


def test_check_honours_switches_and_only(project):
    add_skill(project, "gamma", ["*"], opt_in=True)
    switches(project, skip=["alpha"])
    assert call(project, "--check", "--files", "a.yml").returncode == 0
    assert not ran(project, "alpha") and not ran(project, "gamma") and len(ran(project, "beta")) == 1
    switches(project, enable=["gamma"])
    call(project, "--check", "--files", "a.yml", "--only", "gamma")
    assert len(ran(project, "gamma")) == 1 and len(ran(project, "beta")) == 1
    assert call(project, "--check", "--files", "a.yml", "--only", "nope").returncode == 2


def test_check_keeps_the_edit_hook_when_only_that_event_is_skipped(project):
    switches(project, skip=["alpha:post_tool"])
    done = call(project, "--check", "--files", "a.yml", "--only", "alpha")
    assert done.returncode == 0, done.stdout + done.stderr
    assert ran(project, "alpha") == ["--adapter plain --files a.yml"]


def test_check_without_any_file_check_fails(project):
    switches(project, skip=["alpha", "beta:post_tool", "beta:stop"])
    assert call(project, "--check", "--files", "a.yml").returncode == 1


def test_check_needs_exactly_one_file_source(project):
    assert call(project, "--check").returncode == 2
    assert call(project, "--check", "--all", "--staged").returncode == 2
    assert call(project, "--all").returncode == 2


def test_staged_includes_deletions_and_all_includes_untracked(project):
    git(project, "init", "-q")
    (project / "舊.md").write_text("x\n", encoding="utf-8")
    git(project, "add", "舊.md")
    git(project, "commit", "-qm", "init")
    git(project, "rm", "-q", "舊.md")
    (project / "新.md").write_text("x\n", encoding="utf-8")
    assert call(project, "--check", "--staged").returncode == 0
    assert ran(project, "alpha")[-1].endswith("--files 舊.md")
    assert call(project, "--check", "--all").returncode == 0
    assert "新.md" in ran(project, "alpha")[-1]


def test_check_splits_long_file_lists(project):
    git(project, "init", "-q")
    names = [f"{i:03}-{'x' * 80}.txt" for i in range(400)]
    for name in names:
        (project / name).write_text("", encoding="utf-8")
    done = call(project, "--check", "--all")
    assert done.returncode == 0, done.stdout + done.stderr
    runs = ran(project, "alpha")
    assert len(runs) > 1 and set(names) <= {word for line in runs for word in line.split()}


def test_full_check_leaves_installed_skill_copies_to_their_source(project):
    """skills-lock.json 裡的是裝來的副本，附的錯誤樣本不是專案的檔案；專案自己寫的技能照常檢查。"""
    (project / "skills-lock.json").write_text(json.dumps({"skills": {"alpha": {}}}), encoding="utf-8")
    declare(project / ".agents" / "skills" / "beta", [{"event": "stop"}])
    vendored, local = ".agents/skills/alpha/assets/bad.yml", ".agents/skills/beta/bad.yml"
    assert call(project, "--check", "--only", "alpha", "--files", vendored, local, "a.yml").returncode == 1
    assert ran(project, "alpha") == [f"--adapter plain --files {local} a.yml"]
    # 只剩副本時，編輯類檢查不啟動；收尾檢查看的是整個專案，照樣拿到原清單
    assert call(project, "--check", "--files", vendored).returncode == 1
    assert len(ran(project, "alpha")) == 1 and ran(project, "beta") == [f"--adapter plain --files {vendored}"]


def test_full_check_follows_host_links_to_installed_copies(project):
    (project / "skills-lock.json").write_text(json.dumps({"skills": {"alpha": {}}}), encoding="utf-8")
    link = project / ".claude" / "skills" / "alpha"
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(project / ".agents" / "skills" / "alpha", target_is_directory=True)
    except OSError:
        pytest.skip("這台機器不能建立軟連結")
    call(project, "--check", "--only", "alpha", "--files", ".claude/skills/alpha", "a.yml")
    assert ran(project, "alpha") == ["--adapter plain --files a.yml"]


def test_project_exclude_drops_files_for_that_skill_only(project):
    """專案範本這類單獨檢查一定不過的檔案，由專案逐技能排除；其他技能照查。"""
    switches(project, exclude={"alpha": ["tools/template/*"]})
    call(project, "--check", "--files", "tools/template/course/bad.yml", "a.yml")
    assert ran(project, "alpha") == ["--adapter plain --files a.yml"]
    assert ran(project, "beta") == ["--adapter plain --files tools/template/course/bad.yml a.yml"]
    # 編輯時：只碰到排除的檔案就不啟動
    call(project, "--adapter", "claude", payload=edit(project, "tools/template/x.yml"))
    assert len(ran(project, "alpha")) == 1 and len(ran(project, "beta")) == 2
