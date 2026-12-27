---
type: operations
title: 可觀測性與錯誤處理 Observability
description: 標準 OTEL_* 匯出開關、gRPC 兩側 RED 指標、探針排除、有限指標標籤、各服務自訂指標、ErrorInfo 分流與查詢原文保護。
tags: [observability, opentelemetry, red-metrics, error-handling, privacy]
verified:
  - by: openwiki/0.11.0
    at: 2026-12-27T05:05:43.693Z
sources:
  - id: openwiki-source-16448eeb1948b342fecc67fd
    resource: repo://libs/dotnet/EnvCite.ServiceDefaults/RpcMetrics.cs
  - id: openwiki-source-903ce30a8f2180580606c06e
    resource: repo://libs/dotnet/EnvCite.ServiceDefaults/Telemetry.cs
  - id: openwiki-source-21fad7cd4bf87623e3e5db13
    resource: repo://libs/python/envcite-grpc/src/envcite_grpc/metrics.py
  - id: openwiki-source-a9f0787421caf0da804b71bf
    resource: repo://libs/python/envcite-grpc/src/envcite_grpc/telemetry.py
  - id: openwiki-source-7114b1b5225a2c8a2bbe926d
    resource: repo://services/canon/src/canon/server.py
  - id: openwiki-source-29584a04778f3a3e56326a01
    resource: repo://services/canon/src/canon/telemetry.py
  - id: openwiki-source-08a8752719fa4b1b667c932b
    resource: repo://services/consult/src/EnvCite.Consult/GroundingMetrics.cs
  - id: openwiki-source-6aaa477fb2b1859f3d5d471e
    resource: repo://services/consult/src/EnvCite.Consult/Program.cs
  - id: openwiki-source-34f6db37f2728161c3087d4b
    resource: repo://services/platform/src/EnvCite.Platform.Api/Observability.cs
  - id: openwiki-source-88acee011245db985fd976bf
    resource: repo://services/platform/tests/EnvCite.Platform.Tests/RedMetricsTests.cs
generated: { by: "claude-code", at: "2026-12-27T05:05:43.693Z" }
---

# 可觀測性與錯誤處理（observability, error handling）

## 匯出開關（OTEL_*）

各服務只認標準 `OTEL_*` 鍵；沒設 `OTEL_EXPORTER_OTLP_ENDPOINT` 就不匯出。

- .NET：`AddServiceTelemetry()`，見 [ServiceDefaults](../libraries/dotnet-service-defaults.md)。
- Python：`envcite_grpc.telemetry.configure()`，未設端點時不載入 SDK、不加攔截器，見 [Python 函式庫](../libraries/python.md)。

## RED 指標（rate, errors, duration）

每個一元呼叫一筆耗時直方圖；errors 是 `rpc.response.status_code != OK`。標籤僅 `rpc.system.name`、`rpc.service`、`rpc.method`、`rpc.response.status_code`，兩側一致、可對照。

| 位置 | 指標 | 實作 |
|------|------|------|
| .NET gRPC client（`platform`、`consult`） | `rpc.client.call.duration` | `GrpcClientMetrics`，耗時含重試 |
| `consult` 伺服器 | `rpc.server.call.duration` | `GrpcServerMetrics`，只掛在 `ConsultationGrpcService`，健康檢查不量 |
| `canon` 伺服器 | `rpc.server.call.duration` | `RedMetricsInterceptor` |
| `platform` HTTP | `http.server.request.duration` | ASP.NET Core 標準指標 |

gRPC 失敗在 HTTP 層仍是 200，所以 client 端另有 gRPC 指標。

## 探針與健康檢查（health probes）

- 探針路徑（`/health`、`/grpc.health.v1.Health`）不進追蹤；HTTP 與 gRPC 健康端點以 `DisableHttpMetrics()` 排除指標。
- `platform`：`/health/live` 不查依賴；`/health/ready` 查 `TenancyDbContext`，自帶 2 秒逾時（須短於探針逾時）；`/health/version` 回建置 commit。
- `consult`：gRPC health，只反映排空（`Draining`），不查 `canon`。

## 租戶與案件內容（privacy）

指標標籤只用有限集合，**租戶與請求內容不進指標**；租戶只記在追蹤（`platform` 把已驗證租戶寫入 `tenant.id`）。`RedMetricsTests` 斷言任何指標標籤都不含租戶。問句抽取（`ExtractFacts`）的指標只記事實個數，不記問句與內容。

## 各服務自訂指標（service metrics）

| 指標 | 服務 | 意義 |
|------|------|------|
| `envcite.consult.ground.outcomes` | `consult` | `outcome`（`grounded`、`no_evidence`、`out_of_scope`、`missing_input`、`local_law_uncovered`）× `local_marker`（`none`、`jurisdiction`、`ordinance`）；失敗呼叫不計 |
| `envcite.reasoning.evaluate.duration`、`.in_flight` | `canon` | `Evaluate` 耗時與同時執行數；`busy` 比率是擴容訊號 |
| `envcite.reasoning.extract_facts.duration`、`.facts` | `canon` | `ExtractFacts` 耗時與回傳個數 |
| `canon.rerank.outcomes`、`canon.rerank.duration` | `canon` | 精排結果（`reranked`、`busy`、`error`、`unconfigured`）與端點耗時；降級時查詢照常成功 |
| `envcite.annotation.statements`、`envcite.verification.gate_results` | `canon` | 標註管線各狀態陳述數與閘門結果（讀自資料庫健康檢視） |

`platform` 另掛目錄同步與作答（`AnswerTelemetry`）的 meter 與追蹤來源，並追蹤 Npgsql。

## 錯誤處理（error handling）

- `canon` 回 `google.rpc.ErrorInfo`，呼叫端依 `reason` 分流、不解析訊息字串；清單見 [gRPC 契約](../architecture/grpc-contracts.md)。
- 重試只針對 `UNAVAILABLE`，見 [ServiceDefaults](../libraries/dotnet-service-defaults.md)。
- 指標回呼（標註健康度）查不到資料庫時只記警告、回空，不拖垮服務。
