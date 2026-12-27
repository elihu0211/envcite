---
name: dispatch-skill-hooks
description: "以單一派發器取代逐項接線：每個事件只留一條宿主掛鉤，讀各份 host-hook.json 分派，並提供 --check 供 pre-commit／CI 整批檢查。用於替專案或全域接上派發器、停用某個技能或事件的掛鉤（skip／enable／args），或掛鉤重複觸發、未觸發時；不處理技能本體的新增、移除、更新與指示檔維護。"
license: MIT
compatibility: 需要 uv（Python 3.11+）。派發器裝在專案的 .agents/skills/，或家目錄的同一位置。
metadata:
  author: elihu0211
---

# 派發技能掛鉤

宿主設定裡每個事件只留一條指向 [`scripts/hook.py`](scripts/hook.py) 的掛鉤。它讀同一個技能目錄下各技能的 `host-hook.json`，依事件、工具種類與檔名挑出適用的技能掛鉤平行執行；任一個阻擋就阻擋，訊息一起交給 agent。

支援的宿主、檢查沒過時各宿主怎麼反應，見 [references/hosts.md](references/hosts.md)；宿主清單本身在 [`scripts/_hook_runtime.toml`](scripts/_hook_runtime.toml)。

## 接上

改宿主設定前先取得使用者同意：說明會寫入哪些檔案，以及哪些技能會在編輯、收尾時執行專案的程式。

1. 裝本技能到專案層，專案裡的其他技能也更新到最新。`host-hook.json` 有不認得的鍵時那個技能不執行、只會被點名，`--install` 遇到時什麼都不改。
2. 預覽：`uv run .agents/skills/dispatch-skill-hooks/scripts/hook.py --install --dry-run`。預設接 Claude Code、Gemini CLI 與 Antigravity CLI；只要一個宿主時加 `--host <代號>`，再跑一次可以加別的。Grok Build 會執行 Claude Code 的設定檔，不必另接。
3. 去掉 `--dry-run` 寫入。`--install` 只改派發器自己那一條，其他掛鉤原樣保留；手接的、直接呼叫某個技能 `scripts/hook.py` 的指令要刪掉，否則同一項檢查跑兩次。
4. `--status` 確認沒有「還沒接」與「不是最新」，改一個檔案實際觸發一次，提交改動。

所有專案都要的檢查（宣告了 `user_args` 的技能）裝在家目錄：從 `~/.agents/skills/` 那一份跑 `--install --user`。專案自己的派發器也有同一個技能時，家目錄那一份讓開，不會跑兩次。

## 日常

- **新增、移除、升級技能**：不用改宿主設定。技能宣告了原本沒有的事件或工具種類，或派發器升級後寫法變了（宿主改了工具名、時限）時，`--status` 會指出，再跑一次 `--install`。
- **停用、啟用與專案參數**：改 `.agents/dispatch-hooks.json`。`skip` 的條目是 `技能`、`技能:事件` 或 `技能:事件:宿主`；預設不執行的技能（`--status` 顯示停用、宣告有 `opt_in`）列進 `enable` 才跑。這個專案要多帶的參數寫 `args`，附加在該技能每個事件的參數後面；列到的技能找不到時，全量檢查會失敗。

  ```json
  {
    "skip": ["structure-docs", "build-deck:post_tool"],
    "enable": ["build-knowledge-book"],
    "args": { "audit-obsidian-vault": ["--strict"] }
  }
  ```
- **提交時與 CI 也檢查**：`--check` 不分宿主與事件，每個有檔案檢查的技能跑一次，任一個沒過就非零結束。`--staged` 查暫存區（含刪除），`--all` 查全部檔案，`--only <技能>` 只跑一個：

  ```bash
  uv run --quiet --no-project .agents/skills/dispatch-skill-hooks/scripts/hook.py --check --staged
  uv run --quiet --no-project .agents/skills/dispatch-skill-hooks/scripts/hook.py --check --all
  ```

  用 pre-commit 框架時，一條就涵蓋全部檔案檢查：

  ```yaml
  repos:
    - repo: local
      hooks:
        - id: skill-hooks
          name: 技能的檔案檢查
          entry: uv run --quiet --no-project .agents/skills/dispatch-skill-hooks/scripts/hook.py --check --files
          language: system
          require_serial: true
  ```
- **專案自己的檢查**：放成專案的本地技能（`.agents/skills/<名稱>/` 的 `host-hook.json` 與 `scripts/hook.py`），和裝來的技能走同一條路。
- **沒有觸發**：依序看 `--status`、宿主有沒有信任這個資料夾（見 [references/hosts.md](references/hosts.md)）、工作階段是不是開在這個專案。

## 替技能加上掛鉤

寫 `scripts/hook.py`（用 `_hook_runtime` 讀輸入、回報結果）與一份 `host-hook.json`，只說要檢查什麼，不寫宿主：

```json
{
  "hooks": [
    { "event": "post_tool", "tool": "edit", "files": ["*.md"], "timeout_seconds": 120 },
    { "event": "stop", "args": ["--stop"] }
  ]
}
```

欄位說明見 `scripts/hook.py` 開頭。時限只寫在 `timeout_seconds`：`hook.py` 用 `_hook_runtime` 的 `budget()` 取得剩下的秒數、用 `run_uv()` 執行檢查腳本，逾時或找不到 uv 都會交回原因，不必自己再定一個比它短的秒數。`--check` 一次查很多檔案，給的是上限 600 秒。

## 驗證

修改腳本後執行 `bash scripts/test.sh`。
