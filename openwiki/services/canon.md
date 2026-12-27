---
type: service
title: canon 知識服務
description: Python 知識服務：CanonService 與 ReasoningService、canon CLI、PostgreSQL 唯一真值、遷移不變式、ENVCITE_CANON_* 設定、資料庫角色與分層守門。
tags: [canon, python, grpc-server, postgresql, migrations, cli]
verified:
  - by: openwiki/0.11.0
    at: 2026-12-27T05:05:43.693Z
sources:
  - id: openwiki-source-da2332fd6e5a5114d6580a1d
    resource: repo://services/canon/migrations/0001_baseline.sql
  - id: openwiki-source-74ef7d1ae8cc2000813a710e
    resource: repo://services/canon/src/canon/cli.py
  - id: openwiki-source-ec5763439ca2ea4c1fd46dce
    resource: repo://services/canon/src/canon/migrate.py
  - id: openwiki-source-7114b1b5225a2c8a2bbe926d
    resource: repo://services/canon/src/canon/server.py
  - id: openwiki-source-f045a6399a53e9dd6fb6728e
    resource: repo://services/canon/src/canon/service.py
  - id: openwiki-source-07fa0f911dbcd91cee9692b0
    resource: repo://services/canon/src/canon/settings.py
  - id: openwiki-source-256c6a6c29ce94e015e49e13
    resource: repo://services/canon/src/canon/store/connections.py
  - id: openwiki-source-547c04c235d775f4858a7911
    resource: repo://services/canon/tests/test_architecture.py
  - id: openwiki-source-0f436ffe13e413f573b46111
    resource: repo://services/canon/tests/test_migrations.py
generated: { by: "claude-code", at: "2026-12-27T05:05:43.693Z" }
---

# canon 知識服務（knowledge service）

`services/canon`：共享、不分租戶的知識服務，提供 `CanonService`（法規、條文、檢索、授權圖譜）與 `ReasoningService`（標註與推論），由 [platform](platform.md) 與 [consult](consult.md) 呼叫。深入主題：[語料、檢索與投影](canon-corpus.md)、[標註、驗證與推論](canon-reasoning.md)。

## CLI 入口（canon <subcommand>）

子指令登記在 `cli.py` 的 `SUBCOMMANDS`，日誌由 `cli.main` 統一設定；未知子指令以 `FATAL` 結束。

| 子指令 | 用途 |
|--------|------|
| `serve` | gRPC 伺服器（長駐） |
| `migrate` | 套用 `migrations/*.sql` |
| `sync` | 取得、匯入、授權抽取、檢索投影（排程） |
| `pipeline` | 標註管線：抽取、驗證、接受 |
| `acquire`、`import`、`history`、`guidance`、`ruling`、`judgment`、`annexes`、`annotate`、`verify` | 資料取得、載入與維運 |

## 伺服器組成（server composition）

`server.py` 是組合根：建連線池、依設定接嵌入、精排與事實抽取模型，註冊兩個 servicer、gRPC reflection 與 health（`""` 與兩個服務名皆 `SERVING`）。固定 10 個工作執行緒，同時 RPC 上限 20；嵌入查詢名額 2、精排名額 4，都小於工作執行緒數，避免慢端點占滿伺服器。`SIGTERM` 走 `stop_on_sigterm` 排空。

`CanonServicer` 只轉交給 `endpoints/`（`laws`、`graph`、`search`），並在邊界以 `errors.maps_errors` 把領域錯誤轉成帶 `ErrorInfo` 的狀態（見 [gRPC 契約](../architecture/grpc-contracts.md)）。

## 設定（ENVCITE_CANON_*）

`settings.py` 是環境變數唯一來源；缺漏或不合法時一次列出全部問題（只含名稱與原因，不含值）後結束。主要鍵：

- `ENVCITE_CANON_DSN`（必填）、`ENVCITE_CANON_MODELS`（`models.toml` 路徑；沒有 `[embedding]` 時語意臂關閉）。
- `ENVCITE_CANON_SNAPSHOT_DIR`（讀寫快照的入口）。
- `ENVCITE_CANON_GRPC_PORT`、`ENVCITE_CANON_LEXICAL_MAX_DF`、`ENVCITE_CANON_GUIDANCE_MAX_DF`、`ENVCITE_CANON_RERANK_CANDIDATES`、`ENVCITE_CANON_VOCABULARY_REFRESH_SECONDS`。

遙測只認標準 `OTEL_*`（見[可觀測性](../operations/observability.md)）。

## 資料庫（PostgreSQL）

PostgreSQL 關聯式實表是唯一真值，結構以 `migrations/*.sql` 為準。

- **遷移不變式**：`schema_migration` 記檔名與 SHA-256；已套用的檔內容改變、或磁碟上少了已套用的檔，`migrate` 即失敗。逐檔提交（新列舉值要先提交才能被後面的檔使用）。
- **編號**：四位連續、唯一；僅保留兩組歷史重複（`0002`、`0003`）作為例外（`tests/test_migrations.py`）。兩分支撞號時把自己的檔改到下一個空號。
- `migrate` 與伺服器分開執行，避免多副本啟動時競態。
- **角色**：`canon_reader`、`canon_writer`、`canon_reviewer`。

### 期限即查詢上限

讀取連線在一律回滾的交易內；剩餘期限同時是等連線的上限與 `statement_timeout`。期限已用完直接視為查詢取消（`READ_TIMEOUT`），不誤記為容量用盡。

## 分層守門（test_architecture.py）

- 模組上限 500 行；`__init__.py` 只放 docstring。
- 邏輯不直接讀系統時鐘（改收注入的 `clock.Today`）。
- 核心不匯入來源子包（`canon/law/`），來源之間不互相匯入；只有 `cli.py`、`server.py`、`sync.py`、`acquire/cli.py` 是組合根。
- 對外 HTTP 只經 `net.py` 與 `acquire/web.py`。
- 結束碼只用 `envcite_jobkit.ExitCode`。

## 開發與測試

指令從 `services/canon` 執行：`uv run python -m pytest`、`uv run ruff check .`、`uv run python -m mypy src tests tools`。測試需真實 PostgreSQL（`ENVCITE_CANON_TEST_DSN`，或由 testcontainers 啟動）。共用套件見 [Python 函式庫](../libraries/python.md)。
