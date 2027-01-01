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

所有專案都要的檢查（宣告了 `user_args` 的技能）裝在家目錄：從 `~/.agents/skills/` 那一份跑 `--install --user`，目前只接 Claude Code。專案自己的派發器也有同一個技能時，家目錄那一份讓開，不會跑兩次。

## 日常

- **新增、移除、升級技能**：不用改宿主設定。技能宣告了原本沒有的事件或工具種類，或派發器升級後寫法變了（宿主改了工具名、時限）時，`--status` 會指出，再跑一次 `--install`。
- **停用、啟用與專案參數**：改 `.agents/dispatch-hooks.json`。`skip` 的條目是 `技能`、`技能:事件` 或 `技能:事件:宿主`；預設不執行的技能（`--status` 顯示停用、宣告有 `opt_in`）列進 `enable` 才跑。這個專案要多帶的參數寫 `args`，附加在該技能每個事件的參數後面；列到的技能找不到時，全量檢查會失敗。單獨檢查一定不過的檔案（如專案範本）寫 `exclude`（技能 → 相對專案根的樣式，`*` 跨目錄）：全量檢查不交給該技能，編輯時只碰到這些檔案就不啟動；收尾檢查自己依 git 挑檔，不受影響。

  ```json
  {
    "skip": ["structure-docs", "build-deck:post_tool"],
    "enable": ["build-obsidian-book"],
    "args": { "audit-obsidian-vault": ["--strict"] },
    "exclude": { "build-quarto-docs": ["tools/template/*"] }
  }
  ```
- **提交時與 CI 也檢查**：`--check` 不分宿主與事件，每個有編輯後或收尾檢查的技能跑一次，任一個沒過就非零結束；`skip` 只關其中一個事件的技能照樣檢查。`--staged` 查暫存區（含刪除），`--all` 查全部檔案，`--only <技能>` 只跑一個。`skills-lock.json` 列的技能副本不交給有編輯後掛鉤的檢查（附的範本與錯誤樣本由來源 repo 檢查），專案自己寫的技能照常檢查：

  ```bash
  uv run --quiet --no-project .agents/skills/dispatch-skill-hooks/scripts/hook.py --check --staged
  uv run --quiet --no-project .agents/skills/dispatch-skill-hooks/scripts/hook.py --check --all
  ```

  用 pre-commit 框架時，下面一條就涵蓋上述檢查，各技能自己的 pre-commit 條目不必再接。以下不在內，另接那個技能自己的腳本：只在寫入前檢查的技能（如 `name-files`）、編輯後不查而收尾才查的項目（如 `draw-layered-diagrams` 的 PNG 新鮮度）、vault 不在專案根的 `audit-obsidian-vault`。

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
- **專案自己的檢查**：放成專案的本地技能（`.agents/skills/<名稱>/` 的 `host-hook.json` 與 `scripts/hook.py`），和裝來的技能走同一條路。宣告格式見 [`scripts/manifest.py`](scripts/manifest.py) 開頭，讀輸入、時限與回報用 [`scripts/_hook_runtime.py`](scripts/_hook_runtime.py)。
- **沒有觸發**：依序看 `--status`、宿主有沒有信任這個資料夾（見 [references/hosts.md](references/hosts.md)）、工作階段是不是開在這個專案。用 shell 重導向寫出的檔案不經過編輯工具，只有收尾時看得到。

## 驗證

修改腳本後執行 `bash scripts/test.sh`。
