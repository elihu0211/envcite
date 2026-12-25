# 各宿主的行為

設定檔位置、事件名、工具名、逾時單位與各宿主文件的網址都在 [`../scripts/_hook_runtime.toml`](../scripts/_hook_runtime.toml)，這裡只寫接上之後會遇到的差別。2026-12-22 依清單裡的文件核對；Claude Code（2.1.347）與 Antigravity CLI（1.5.31）的寫入前、編輯後、收尾三種情形同日在暫存專案實跑過，其他宿主只核對文件。

## 檢查沒過時

| 宿主 | 寫入或執行前 | 編輯後 | 收尾 |
|------|--------------|--------|------|
| Claude Code、Grok Build 終端版 | 擋下工具 | 編輯留著，問題交給 agent | 要 agent 續跑 |
| Grok Build 桌面版（`.cursor/hooks.json`） | 不接 | 沒有寫明的回饋欄位，靠收尾補上 | 以後續訊息要 agent 續跑 |
| Gemini CLI | 擋下工具 | 問題取代工具結果 | 要 agent 重做 |
| Antigravity CLI | 擋下工具 | 問題取代工具結果，開頭註明工具已執行 | 要 agent 續跑 |

收尾檢查只要求續跑一次：已續跑過仍沒過就改成提醒，因為違規可能早於這次對話或 agent 修不了。使用者取消、出錯或工作階段結束時的收尾事件不分派。

派發器跑不起來、單一技能逾時或當掉時只提醒，不擋工具。

## 各宿主要注意的

- **Claude Code**：專案的 `.claude/settings.json` 只套用在開在該專案的工作階段。
- **Grok Build**：有兩個介面。終端版（`grok`）讀 `.grok/hooks/*.json`，桌面版（原 Cursor）讀 `.cursor/hooks.json`，兩者預設都另外執行 `.claude/settings.json` 的掛鉤，所以不主動新建前兩個檔案。已經有的會維護；兩邊都有接線時只跑它自己那一條。終端版關掉 Claude 相容（`[compat.claude] hooks = false`）時用 `--host grok` 另接。終端版的專案掛鉤要先信任資料夾（`/hooks-trust`）才會執行，桌面版沒有這一步。終端版開了 `[features] cursor_hook_entries`（預設關）也會執行 `.cursor/hooks.json` 的收尾掛鉤；`.claude/settings.json` 也接了時，同一項收尾檢查會跑兩次。
- **Gemini CLI**：2026-06-18 起不再服務免費與 Google AI Pro／Ultra 使用者，這些人改用 Antigravity CLI；Gemini Code Assist Standard／Enterprise 與付費 API key 不受影響（[公告](https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/)）。
- **Antigravity CLI**：掛鉤逾時或結束碼非零一律放行。沒有工作階段結束事件。一個掛鉤要求續跑後，排在它後面的收尾掛鉤這次不執行。通過與執行環境問題沒有欄位可以告訴使用者，只進宿主的 log。

## 新增宿主

協定和現有的相同時，在 `_hook_runtime.toml` 加一段就好；輸入或輸出格式不同才需要在 `_hook_runtime.py` 加一種 adapter。這兩份是共用模組的副本，改來源那一份再同步。
