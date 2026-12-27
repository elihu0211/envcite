---
type: service
title: platform 控制平面與對外 REST
description: 多租戶控制平面：API key 認證、方案與模組、限流、計量、冪等接地端點，以及呼叫 canon 與 consult 的 gRPC 邊界。
tags: [platform, rest, multi-tenancy, api-key, metering, idempotency, dotnet]
verified:
  - by: openwiki/0.11.0
    at: 2026-12-27T05:05:43.693Z
sources:
  - id: openwiki-source-d9177b314d39e3bff41fce74
    resource: repo://services/platform/openapi/openapi_v2.json
  - id: openwiki-source-f144115681c226c4bc47380f
    resource: repo://services/platform/src/EnvCite.Platform.Api/PlatformPipeline.cs
  - id: openwiki-source-1470d5a410e498e4fcef6651
    resource: repo://services/platform/src/EnvCite.Platform.Api/PlatformServices.cs
  - id: openwiki-source-47ef857cb4d3e2a79cb739cd
    resource: repo://services/platform/src/EnvCite.Platform.Api/Program.cs
  - id: openwiki-source-2161f6d93ed2c3f131cfd00a
    resource: repo://services/platform/src/EnvCite.Platform.Modules.ApiAccess/ApiAccessModule.cs
  - id: openwiki-source-1105f1ae78e4074db37e3bf4
    resource: repo://services/platform/src/EnvCite.Platform.Modules.ApiAccess/ApiKeyAuthenticationHandler.cs
  - id: openwiki-source-21e51c5dd3b7de1d8a1554e6
    resource: repo://services/platform/src/EnvCite.Platform.Modules.ApiAccess/PlanAuthorization.cs
  - id: openwiki-source-8ae6188b82ac24f8a9783679
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Consult/ConsultEndpoints.cs
  - id: openwiki-source-1d05a3095cc4f7d541906a6b
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Metering/Idempotency.cs
  - id: openwiki-source-9a199b30e2fa2f2affce1e6f
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Metering/IdempotencyRetention.cs
  - id: openwiki-source-ae5d5a055de6168a8095c91a
    resource: repo://services/platform/src/EnvCite.Platform.SharedKernel/ModuleEndpointFilter.cs
  - id: openwiki-source-0815c5f552e58b01b7343a05
    resource: repo://services/platform/src/EnvCite.Platform.SharedKernel/PlatformGrpcClient.cs
  - id: openwiki-source-e27c30cf1c4635c8f672616d
    resource: repo://services/platform/tests/EnvCite.Platform.Tests/ArchitectureTests.cs
generated: { by: "claude-code", at: "2026-12-27T05:05:43.693Z" }
---

# platform 控制平面與對外 REST

`services/platform` 是外部客戶端的唯一入口。它管理租戶、API key、方案、限流與計量，經 gRPC 呼叫共享的 [canon](canon.md) 與租戶隔離的 [consult](consult.md)。整體位置見[架構總覽](../architecture/overview.md)；回答管線、入口與 MCP 見 [platform 有依據回答](platform-answer.md)。

## 模組化單體

單一部署單位，各模組以 `AddXModule()` 註冊，組合根是 `AddPlatform`。`ArchitectureTests` 守住依賴方向：

- 模組只能參考 `SharedKernel` 與 `Data`；唯一例外是 `Modules.Consult` 參考 `Modules.Canon`。
- `SharedKernel` 不參考任何平台專案；`Data` 與 `Web` 只參考 `SharedKernel`。
- 組合根以外不注入 `IServiceProvider`；`/v2` 端點回傳 typed results。

## `/v2` 請求如何通過

1. **認證**：`Authorization: Bearer <key>`。以前綴查出 key（唯一的跨租戶查詢），定時間比對雜湊，檢查撤銷與到期，再由租戶 claim 解析租戶。`/v2` 只接受 `ApiKey` scheme，cookie 無效。
2. **方案**：資料端點要求有效方案，否則 `402`。授權在限流之前，不耗額度。管理端點（`/v2/me`、`/v2/api-keys`、`/v2/usage`）不需方案。
3. **限流**：以租戶與方案名稱分區的 fixed window，超限 `429`。
4. **模組**：端點另以 `RequireModule` 檢查租戶是否啟用該領域模組，未啟用回 `403`。
5. **逾時**：`/v2` 群組另有兜底請求逾時。

資料端點含法規、條文、`/v2/search`、`/v2/reasoning/evaluate` 與 `/v2/ground`；契約真值是 `services/platform/openapi/openapi_v2.json`（建置時產生）。SCIM（`/scim/v2`）與網頁介面不在 `/v2` 群組內。

## 租戶隔離與 gRPC 邊界

下游 client 一律經 `AddPlatformGrpcClient` 註冊，自動帶 `x-tenant-id`（取自 Finbuckle 租戶 context，不讀 `HttpContext`）與 `x-request-id`。上游錯誤統一對映：

| gRPC | 結果 |
|------|------|
| `NOT_FOUND` | 找不到法規 |
| `INVALID_ARGUMENT` | 輸入無效（400） |
| `RESOURCE_EXHAUSTED` | 暫時不可用（可用獨立代碼區分） |
| `UNAVAILABLE`、`DEADLINE_EXCEEDED` | 暫時不可用（503） |

失敗以穩定的 `Outcome.Code`（`OutcomeCodes`）識別，訊息固定英文。連線、重試與指標見 [ServiceDefaults](../libraries/dotnet-service-defaults.md) 與[可觀測性](../operations/observability.md)。

## `POST /v2/ground` 與冪等性

有法源與拒答都回 `200`（以 `outcome` 區分），兩者都計量一次 `consult.ground`；錯誤不計。可帶 `Idempotency-Key`（1–255 個英數與 `-_.:~`）：

- 同租戶、同 key、同內容重送：回放第一次回應（`Idempotent-Replayed: true`），不再呼叫 `consult` 也不計量。
- 同 key 不同內容：`422`。
- 只記成功回應；回應與用量一起儲存。視窗由 `Platform:Idempotency:Window` 設定（預設 24 小時，範圍 1 分鐘至 7 天），過期紀錄每小時清除。

端到端順序見[接地流程](../workflows/grounding.md)。

## 啟動與設定

- 環境變數鍵名如 `ENVCITE_Section__Key`，是與部署庫的契約；設定群組實作 `ISectionOptions`，啟動時驗證。
- 服務圖驗證（`ValidateScopes`、`ValidateOnBuild`）在所有環境開啟。
- 可依設定在啟動時遷移資料庫；開發種子資料只在 Development。營運者命令列在遷移後執行完即結束。

## 測試

`dotnet test` 需要 Docker（Testcontainers PostgreSQL），上游服務以行程內 gRPC fake 取代。指令見 `services/platform/AGENTS.md`。
