---
type: operations
title: CI 與品質關卡
description: 平台中性的 ci/ 腳本、detect-changes 路徑分流、proto／OpenAPI／文件／產生碼關卡、ci/test-*.sh 離線測試與映像建置。
tags: [ci, quality-gates, github-actions, openapi, docker-images]
verified:
  - by: openwiki/0.11.0
    at: 2026-12-27T05:05:43.693Z
sources:
  - id: openwiki-source-bf5be0c9253ed1d07b502e10
    resource: repo://.githooks/pre-commit
  - id: openwiki-source-164e2da859b5277df81c7d94
    resource: repo://.github/workflows/ci.yml
  - id: openwiki-source-8c788a36f4f638a16ba287f5
    resource: repo://.github/workflows/release-images.yml
  - id: openwiki-source-7fb171daf7d413a51d156eb0
    resource: repo://ci/build-image.sh
  - id: openwiki-source-d0c4f22cd9fc66882c869087
    resource: repo://ci/check-docs.py
  - id: openwiki-source-6ae33835b22c924c1d8ebacf
    resource: repo://ci/check-no-changes.sh
  - id: openwiki-source-ddc845e4a4a39089a06cbf1f
    resource: repo://ci/check-openapi.sh
  - id: openwiki-source-8eb2bcb8582ee8acbd6f5439
    resource: repo://ci/check-regenerated.sh
  - id: openwiki-source-c7a548d4c0cf03e897d562e9
    resource: repo://ci/retry-transient.sh
  - id: openwiki-source-37a531c187e895a3801b12eb
    resource: repo://ci/test-platform-neutral.sh
generated: { by: "claude-code", at: "2026-12-27T05:05:43.693Z" }
---

# CI 與品質關卡（CI, quality gates）

原則：**邏輯在 `ci/` 腳本，`.github/workflows/ci.yml` 只決定何時跑、傳什麼參數**。腳本不讀 CI 平台變數（`ci/test-platform-neutral.sh` 掃描 `ci/*.sh` 與 `.githooks/*` 擋下 `CI_*`、`GITHUB_*`、`GITLAB_*`），所以本機與 CI 用同一個指令。

## 觸發與分流（triggers, routing）

`ci.yml` 在 `pull_request` 與推送到 `main` 時執行。`changes` job 呼叫 `ci/detect-changes.sh`，其他 job 依輸出旗標決定是否執行；`gate` job 永遠執行。檢查類 job 只在 PR 執行，依賴與映像在 push 上依路徑執行。分流規則見[系統總覽](../architecture/overview.md)。

## PR 關卡（pull request gates）

| Job | 做什麼 |
|-----|--------|
| `proto` | `ci/check-proto.sh`：`buf lint` 與 `buf breaking`（見 [gRPC 契約](../architecture/grpc-contracts.md)） |
| `openapi` | `ci/check-openapi.sh`：`oasdiff breaking` 比對基準分支的 `openapi_v2.json` |
| `platform` | locked restore、build、`ci/check-no-changes.sh openapi/`、`dotnet test` |
| `platform-format` | `dotnet format --verify-no-changes` |
| `consult` | build、format、test |
| `canon` | `ruff`、`mypy`、`pytest`（以 `pgvector` PostgreSQL service，`ENVCITE_CANON_TEST_DSN`） |
| `segmenter`、`jobkit` | 各套件自己的 `ruff`、`mypy`、`pytest` |
| `python-proto` | `ci/check-regenerated.sh` 重新產生 `envcite-proto` 並比對，再跑 `mypy` |
| `docs` | `python3 ci/check-docs.py` |
| `dockerfile` | `hadolint` 三個 Dockerfile |
| `renovate-config` | `renovate-config-validator --strict` |
| `ci-scripts` | `ci/test-*.sh` 離線測試 |

### 兩類「產生物一致」檢查

- `check-no-changes.sh`：建置後用 `git status` 看已提交產生物是否過期（`platform` 的 `openapi/`）。git 本身失敗也算失敗。
- `check-regenerated.sh`：重新產生前後各留快照再 `diff`，不依賴 git（`envcite-proto`）。

### OpenAPI 破壞性變更

預設有 `ERR` 等級破壞就失敗。PR 加 `api-breaking` 標籤時，workflow 傳 `--allow-breaking`：照樣列出破壞處但不讓檢查失敗。是否放行是 workflow 的政策，腳本不判斷。`check-openapi.sh` 與 `check-proto.sh` 都會在基準分支尚無規格時明示跳過，取回失敗則直接失敗。

## 文件檢查（check-docs.py）

掃描所有 `.md`（略過點開頭目錄但保留 `.agents`，以及 `bin`、`obj`、`node_modules`、`__pycache__`）：

- 知識節點須有 front-matter，且包在檔首 HTML 註解中（註解內不能有 `--`）。`type` 限 `reference`、`how-to`、`tutorial`、`explanation`；`how-to`／`tutorial` 必須有 `applies-to`；`owns` 概念 id 須 kebab-case 且全庫唯一。
- `AGENTS.md`、`DESIGN.md`、`SKILL.md` 與部分目錄不檢查 front-matter，但連結照檢查。
- 相對連結目標與標題錨點必須存在。

`openwiki/` 不是點開頭目錄，也不在略過清單，因此其中的 `.md` 一併被當成知識節點檢查；以 `---` 圍欄或其他 `type` 值寫的 front-matter 不符上述規則。

## 映像（images）

`ci/build-image.sh` 負責 registry 登入、buildx builder 與建置；只有加 `--push` 才推送。密碼只從 `REGISTRY_PASSWORD` 讀、經 stdin 傳給 `docker login`。`ci.yml` 僅在 push 到 `main` 時推送到 `ghcr.io`，PR 只驗證建置。`release-images.yml`（手動或該 workflow 檔變動時）一次推三個服務映像，版本從 `ci.yml` 的 `env` 讀取。

暫時性 registry 錯誤用 `ci/retry-transient.sh` 重試（只認逾時與 5xx／限流特徵，不重試確定性失敗）。

## 本機 hook

`.githooks/pre-commit` 先跑預設分支守門（`.agents/skills/guard-default-branch`），再跑 `format-staged.sh`。
