# AGENTS.md

## Project

服務、目錄與各自的 README、AGENTS 見根 [`README.md`](README.md) 的目錄表；本機開發環境見 [`CONTRIBUTING.md`](CONTRIBUTING.md)。

各服務另有巢狀 `AGENTS.md`，**該樹之內以它為準**。

## 單一倉庫，獨立部署

每個 `services/*` 是各自獨立部署的服務；各用原生工具（`dotnet`、`uv`），CI 分流靠 `ci/detect-changes.sh` 的路徑，不引入 Bazel／Pants／Nx。

## Commands

各服務的指令見其 `AGENTS.md`，從**該服務目錄**執行。跨服務的從**倉庫根**執行。

版本與建置設定只在倉庫根一份，各服務共用：

- .NET（含 `libs/dotnet/`）：`global.json`、`Directory.Packages.props`、`Directory.Build.props`、`.editorconfig`
- Python：uv workspace 的 `pyproject.toml`、`uv.lock`；成員只列套件名稱；加依賴用 `uv add --raw <pkg>`；`uv.lock` 只經 `uv add`／`remove`／`lock` 改
- 有相容性理由的下界（如 `envcite-proto` 的 protobuf 執行期）把理由寫在該下界旁邊
- 收不進上述檔案的工具與映像版本，同一次提交改完 [`CONTRIBUTING.md`](CONTRIBUTING.md)「升級版本」表上的每一處

```bash
# 契約
DISABLE_TELEMETRY=1 npx @bufbuild/buf@<BUF_VERSION> lint
DISABLE_TELEMETRY=1 npx @bufbuild/buf@<BUF_VERSION> breaking --against '.git#branch=main'
```

`<BUF_VERSION>` 取 `.github/workflows/ci.yml` 的 `BUF_VERSION`。

### 平行 worktree

每條分支一棵 [Worktrunk](https://worktrunk.dev) worktree，環境由 `.config/wt.toml` 建立；本機伺服器用 `wt platform`、`wt canon`、`wt consult` 起，port 由分支推導。資料庫（各分支共用）、連線設定與本機種子帳號見 `CONTRIBUTING.md`。

## 目錄配置與擴充判準

目錄在下表的條件命中時才建立。

| 內容 | 位置 | 何時才建 |
|------|------|----------|
| 可獨立部署的服務 | `services/<name>/` | 新增服務時 |
| 契約 | `proto/envcite/<service>/v1/` | 該服務有對外 API 時 |
| 跨服務共用程式碼 | `libs/<lang>/<name>/` | 服務內的程式碼**出現第二個消費端時**才抽出，不是「將來可能要用」；本身有獨立依賴與測試週期的函式庫（如 `envcite-segmenter`）可一開始就建在這裡 |
| 服務映像 | `services/<name>/Dockerfile` | 該服務要部署時 |
| 部署清單 | 部署庫，**不在本倉庫** | 部署規則（含清單與程式碼一起改時的順序）見容器層 `core-env-saas/AGENTS.md` |

- **契約維持單一 buf 模組**（模組根是 `proto/`，import 路徑為 `envcite/<service>/v1/...`），除非某領域需要獨立發佈到 schema registry。
- **新增服務時 CI 要改**：`.github/workflows/ci.yml` 的 job、`ci/detect-changes.sh` 的路徑與 `proto` 觸發；要部署的服務再加映像 job。workflow 維持單檔，超過三到四個服務才拆檔。
- **標籤用 `<service>/vX.Y.Z`**，不用倉庫層單一版本號。

## Contract

- `proto/envcite/**` 是 gRPC API 的**單一真值**。各服務的程式碼都從這份契約產生，契約只此一份。
- API 文件：欄位語意寫在 `.proto` 註解；跨服務的組合與呼叫端接法寫在 `proto/README.md`（buf 模組文件）。改契約時兩者一起改。
- 現行套件必須通過 `buf breaking`（WIRE_JSON：守線路與 JSON 相容）；刪除欄位時以 `reserved` 保留其號碼與名稱。破壞性變更開新套件版本，消費者遷完後整個刪除舊版套件（含產生碼、健康名稱與部署探針），不並存、不留相容層；WIRE_JSON 不檢查整個套件的刪除，不必為此放寬 `buf breaking`。
- 改 proto 的 pull request 必須同時更新兩側產生碼，一件事一個 pull request。
- 服務本身不驗證 gRPC 呼叫端；只准指定服務呼叫由部署環境執行（見 `proto/README.md`）。

## Conventions

- 人讀文件 → `README.md`（每個目錄一份，總覽在根；本機開發環境在 `CONTRIBUTING.md`）；agent 作業 → 本檔與 skills。
- **知識文件的組織**（概念節點、任務入口、front-matter）以容器層為準，見 `core-env-saas/AGENTS.md` 的「知識文件」；本檔不重述。文件 front-matter 與相對連結由 `ci/check-docs.py` 在 CI 檢查，本機從倉庫根 `python3 ci/check-docs.py`。front-matter 放在檔首的 HTML 註解裡，否則 GitHub 會把檔首畫成表格。
- **文件只寫不會過時的**：規範、不變式、契約（端點、欄位、設定鍵、格式；寫在擁有該概念的 README）與指向真值的指標。版本、清單、預設值、事件名稱、日期、「目前／尚未」這類現況，以程式碼與測試為準，不寫進文件；決策論據寫在 pull request 說明，不寫進 `AGENTS.md`（作業規範寫進論據必然過期）。
- **可觀測性各服務同一約定**：只認標準 `OTEL_*` 鍵，沒設 `OTEL_EXPORTER_OTLP_ENDPOINT` 就不匯出；指標標籤只用有限集合，租戶與請求內容不進指標。RED 指標的兩側對照見 `proto/README.md`。
- **CI 的邏輯在 `ci/` 腳本，`.github/workflows/ci.yml` 只決定何時跑、傳什麼參數**：腳本不讀 `CI_*` 等平台變數（`ci/test-platform-neutral.sh` 擋），平台資訊由 job 轉成參數，所以同一支腳本在本機與 CI 以同一指令執行。新增會被 job 呼叫的腳本，同時補 `ci/test-*.sh` 的離線測試。
- **配置檔與腳本的註解**：繁體中文，只寫「為什麼」與前提，不寫程式本身已說明的「做什麼」，不寫日期與事件經過；不用裝飾分隔線；JSON 沒有註解，用 `description` 欄位。
- 新增或搬動目錄、服務時，同一次提交更新根 `README.md` 的目錄表與各 `AGENTS.md` 的索引。
- 本檔保持簡短；長流程 → `.agents/skills/<name>/SKILL.md`。各服務的 `AGENTS.md` 只寫該服務獨有的，倉庫層規範以本檔為準、不重複。

## Layering

| 層 | 路徑 | 載入時機 |
|----|------|----------|
| Baseline | 本檔；各服務巢狀 `AGENTS.md`（該樹之內以它為準） | 一律 |
| Skills | `.agents/skills/<name>/SKILL.md`（[規格](https://agentskills.io/specification)） | 需要時 |
| 共用 skills | 專案層安裝（`npx skills add … -a codex`）在 `.agents/skills/`，來源 commit 與雜湊釘在根的 `skills-lock.json`，兩者都進版控 | 同上；`update_skills.py start` 更新（見下方「共用 skill 不手改」），看過差異後以 PR 合併 |
| Claude Code | 原生讀本檔與巢狀 `AGENTS.md`；`.claude/skills/<name>` → **逐 skill** symlink 至 `../../.agents/skills/<name>`（不 symlink 整個 `skills` 目錄） | 僅 Claude Code |
| Gemini 橋接 | `.gemini/settings.json` → `context.fileName: ["AGENTS.md"]` | 僅 Gemini CLI（其預設為 `GEMINI.md`） |
| Cursor rules | `.cursor/rules/*.mdc`（有路徑限定的指引時才建） | 僅 Cursor |

- 共用 agent 設定（`.agents/`、`.gemini/`）只放倉庫根，服務層不重複。
- 倉庫專屬 skill 寫在 `.agents/skills/`，`skills-lock.json` 有列的才是共用的；`.claude/skills/` 內只放 symlink，**不要**另立一棵樹。
- 共用 skill 不手改：改在其來源 repo（`elihu0211/agent-skills`），再照技能 `maintain-agent-context`〈更新專案技能〉更新：`update_skills.py start` 在一次性 worktree 更新並提交，審 diff 後把該分支開 PR 並 squash 合併，再跑 `finish`。不在主目錄跑 `npx skills update`，也不另設排程開 PR 的 workflow（只留這一條更新路徑）；有 `skills-lock.json` 後，`sys-update -n` 的 `pskills` 會提醒落後。全域安裝（`-g`）只放本倉庫流程不依賴的個人工具。
- 宿主掛鉤（`.claude/`、`.gemini/`、`.agents/hooks.json`）每個事件只接 `dispatch-skill-hooks` 一條，由它分派各技能的檢查；本庫自己的檢查也寫成 `.agents/skills/<name>/`（`host-hook.json` 與 `scripts/hook.py`），不另在宿主設定接指令。
- 只服務單一服務的 skill 放 `services/<name>/.claude/skills/`（Claude Code 會巢狀探索）。
- 基準只有本檔：不新增 `.cursorrules`、`GEMINI.md`、`CLAUDE.md` 或其他平行基準檔。Claude Code 只在工作目錄及其上層沒有任何 `CLAUDE.md`／`CLAUDE.local.md` 時才讀 `AGENTS.md`（v2.1.277 起），所以個人覆寫放 `~/.claude/CLAUDE.md` 與 `.claude/settings.local.json`。

## Safety

- 不提交機密或真實 `.env*` 值。
- 不在 `main` 上改動或 commit：先開分支，走 pull request（擋下的 hook 見 `CONTRIBUTING.md`「從開發到上線」）。
- 動手前先問：force-push、改寫歷史、正式環境部署、破壞性資料庫操作、對共用資料庫套用遷移。
- 分支收尾（落地或交接）依容器層 `core-env-saas/AGENTS.md`。
- 產生物與各服務專屬的禁改路徑、資料來源標示，見各巢狀 `AGENTS.md`（`envcite-proto` 的產生碼見其 README）。

## Done when

受影響服務的 lint／typecheck／test 與 `buf lint` 通過——由 `.github/workflows/ci.yml` 依路徑分流強制。

<!-- OPENWIKI:START -->

## OpenWiki

This repository has a generated `openwiki/` evidence index. It is optional just-in-time context, not required startup reading.

- Do not enumerate, preload, or search wikis at task start. Use retrieval when the user asks for it, when unfamiliar architecture or dependency behavior materially affects the task, or when source inspection leaves an important uncertainty. Stop once the question is grounded.
- When those conditions apply and OpenWiki retrieval tools are available, use `openwiki_search` for just-in-time context and `openwiki_read` for the relevant complete sections. If search returns `workspace_required`, ask which listed workspace to use and retry with its ID.
- Use `openwiki_list_workspaces` or `openwiki_list_wikis` when workspace membership itself needs to be discovered.
- If the retrieval tools are unavailable, read `openwiki/quickstart.md` and follow its links to the relevant pages.
- Treat source code and tests as authoritative. A brief's unknowns and review items are verification gaps, not automatic requirements.
- Prefer the narrowest quiet validation that proves the changed behavior. Preserve complete failure output.

Use the repository's documented maintenance process to refresh generated pages after source changes. Check its configuration and completed runs before relying on automatic updates. Do not hand-edit generated OpenWiki pages unless explicitly asked; prefer updating source code/docs and letting OpenWiki regenerate.

<!-- OPENWIKI:END -->
