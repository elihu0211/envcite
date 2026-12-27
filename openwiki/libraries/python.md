---
type: library
title: Python 共用套件
description: uv workspace 內不發佈的四個套件：envcite-grpc（連線、遙測、關閉）、envcite-jobkit（批次政策與結束碼）、envcite-proto（產生碼）、envcite-segmenter（中文斷詞）。
tags: [python, uv-workspace, grpc, batch-jobs, tokenizer]
verified:
  - by: openwiki/0.11.0
    at: 2026-12-27T05:05:43.693Z
sources:
  - id: openwiki-source-f56cf7c53319c2b4caca04a0
    resource: repo://libs/python/envcite-grpc/src/envcite_grpc/connection.py
  - id: openwiki-source-a57e94681d13d6bf9d34c486
    resource: repo://libs/python/envcite-grpc/src/envcite_grpc/deadline.py
  - id: openwiki-source-21fad7cd4bf87623e3e5db13
    resource: repo://libs/python/envcite-grpc/src/envcite_grpc/metrics.py
  - id: openwiki-source-4514247fa6ebb2faedc5835b
    resource: repo://libs/python/envcite-grpc/src/envcite_grpc/shutdown.py
  - id: openwiki-source-a9f0787421caf0da804b71bf
    resource: repo://libs/python/envcite-grpc/src/envcite_grpc/telemetry.py
  - id: openwiki-source-4f36a554ad2ea531be2cad3a
    resource: repo://libs/python/envcite-jobkit/pyproject.toml
  - id: openwiki-source-9d658ba50437730f499c36bd
    resource: repo://libs/python/envcite-jobkit/src/envcite_jobkit/errors.py
  - id: openwiki-source-7ba29ee99cea2b7df5f09e36
    resource: repo://libs/python/envcite-jobkit/src/envcite_jobkit/exitcodes.py
  - id: openwiki-source-d3c58ee3bb148a4de135ca16
    resource: repo://libs/python/envcite-jobkit/src/envcite_jobkit/policy.py
  - id: openwiki-source-7bc3ac42b9723efb7f9282a5
    resource: repo://libs/python/envcite-jobkit/src/envcite_jobkit/runner.py
  - id: openwiki-source-26a8d103ba821d2326674ca2
    resource: repo://libs/python/envcite-segmenter/pyproject.toml
  - id: openwiki-source-aafa59a73648e33aefa86311
    resource: repo://libs/python/envcite-segmenter/src/envcite_segmenter/__init__.py
  - id: openwiki-source-05ccef8d4cf1698187f20464
    resource: repo://pyproject.toml
  - id: openwiki-source-ac63dbf8931e6186347f9cac
    resource: repo://services/canon/pyproject.toml
generated: { by: "claude-code", at: "2026-12-27T05:05:43.693Z" }
---

# Python 共用套件（libs/python）

`libs/python/*` 是根 uv workspace 成員，不對外發佈；目前的使用端是 [canon](../services/canon.md)。

| 套件 | 職責 | 第三方依賴 |
|------|------|-----------|
| `envcite-grpc` | gRPC 連線選項、期限讀取、遙測、優雅關閉 | `grpcio`、OpenTelemetry |
| `envcite-jobkit` | 批次 Job 的政策、斷路器、隔離與結束碼 | 無（只用標準庫） |
| `envcite-proto` | `proto/` 的 Python 產生碼 | `grpcio`、`protobuf` |
| `envcite-segmenter` | 索引端與查詢端共用的中文斷詞 | 無 |

## envcite-grpc

- **連線選項成套**（`connection.py`）：伺服器連線最長 5 分鐘、寬限 30 秒後 GOAWAY，促使用戶端重連並重新解析 DNS；客戶端 keepalive 60 秒，伺服器容許的最短 ping 間隔 30 秒，前者必須大於後者。`client_options()` 只對唯讀服務開 `UNAVAILABLE` 重試（最多 3 次，含 retry throttling）。改任一側要對照 [.NET client](dotnet-service-defaults.md)。
- **期限**：`remaining_seconds()` 把 gRPC「沒有期限時回極大值」正規化為 `None`。
- **關閉**：`stop_on_sigterm()` 先回報 `NOT_SERVING` 排空 3 秒，再讓進行中的 RPC 在 25 秒寬限內完成。
- **遙測**：`configure()` 在沒設 `OTEL_EXPORTER_OTLP_ENDPOINT` 時回空清單、不載入 SDK；設了就掛 RED 攔截器與追蹤攔截器。`rpc.server.call.duration` 只帶 service、method、status 等有限標籤。見[可觀測性](../operations/observability.md)。

## envcite-jobkit

`run(source, handler, policy)` 逐項處理並回傳結束碼。處置由例外分類決定：

| `Disposition` | 行為 |
|---------------|------|
| `ISOLATE` | 記入 dead letter，繼續 |
| `ENDPOINT` | 計入斷路器，退避重試；重試用盡則隔離 |
| `FATAL` | 回 `FATAL` |
| `UNEXPECTED` | 記錄後回 `FAILED` |

`ExitCode` 是與部署端的契約，數值不可更動：`OK=0`、`FAILED=1`、`FATAL=2`、`TEMPFAIL=75`。時間或件數預算用完以 `OK` 結束，剩下的留給下次。`Policy` 的來源優先序：環境變數（`ENVCITE_JOBKIT_*`）> TOML 檔 > 呼叫端預設 > 內建；設定檔有未知欄位會報錯。`canon` 的投影、同步與取得流程都依此框架。

## envcite-proto

產生碼提交進版控、不手改；流程見 [gRPC 契約](../architecture/grpc-contracts.md)。

## envcite-segmenter

索引端與查詢端必須用同一個 `Segmenter`：不一致不會報錯，只會讓命中變少。做法是 lexicon 內的用語做最長匹配整詞保留，其餘漢字切成相鄰二字組，英數字連續成詞並轉小寫。`tokenizer_id` 由 `ALGORITHM` 版本與 lexicon 摘要組成；任一改變，既有索引即視為過期並重建。詳見 [canon 語料管線](../services/canon-corpus.md)。

## 測試

`envcite-jobkit` 與 `envcite-segmenter` 有自己的 `tests/`；指令從倉庫根執行 `uv run python -m pytest <套件路徑>`。
