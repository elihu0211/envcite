---
type: service
title: consult 接地服務
description: 租戶隔離的 Ground 管線：向 canon 檢索、由程式指派封閉引用代號、依規則判定可否作答；不執行生成模型。
tags: [consult, grounding, citations, refusal, dotnet, grpc]
verified:
  - by: openwiki/0.11.0
    at: 2026-12-27T05:05:43.693Z
sources:
  - id: openwiki-source-ea26f92b0a9a7ad58a871b52
    resource: repo://services/consult/src/EnvCite.Consult/appsettings.json
  - id: openwiki-source-eabacd6c4dd203e50850d749
    resource: repo://services/consult/src/EnvCite.Consult/CanonSearch.cs
  - id: openwiki-source-c4bd6d6ce420aeb4f96eb3b0
    resource: repo://services/consult/src/EnvCite.Consult/ConsultationGrpcService.cs
  - id: openwiki-source-e092a225d2e271a59adc3d98
    resource: repo://services/consult/src/EnvCite.Consult/Draining.cs
  - id: openwiki-source-288e09a4b1302d52dcdd11f1
    resource: repo://services/consult/src/EnvCite.Consult/Grounding.cs
  - id: openwiki-source-3141a624936545dca6ad3d9d
    resource: repo://services/consult/src/EnvCite.Consult/LocalMarker.cs
  - id: openwiki-source-6aaa477fb2b1859f3d5d471e
    resource: repo://services/consult/src/EnvCite.Consult/Program.cs
  - id: openwiki-source-1bfc55ef0ecf2cb1c50913d5
    resource: repo://services/consult/src/EnvCite.Consult/Relevance.cs
  - id: openwiki-source-a977a47c6931d0d32deb8122
    resource: repo://services/consult/tests/EnvCite.Consult.Tests/GroundServiceTests.cs
generated: { by: "claude-code", at: "2026-12-27T05:05:43.693Z" }
---

# consult 接地服務（grounding service）

`services/consult` 只實作 `envcite.consult.v3.ConsultationService.Ground`：為呼叫端的語言模型備妥可引用的封閉證據集，或明確拒答。它不執行生成模型，也不儲存語料，所有法律事實來自 [canon](canon.md)。端到端流程見[接地流程](../workflows/grounding.md)。

## 管線（retrieve → ground → assess）

`ConsultationGrpcService` 先驗證 `x-tenant-id`（缺少回 `INVALID_ARGUMENT`）與 `sources`（目前只登記 `law`，不認得的回 `INVALID_ARGUMENT`），再執行 `GroundingPipeline`：

1. 空白問句在檢索前拒答（`MISSING_INPUT`）。
2. **retrieve**：`ICanonSearch` 呼叫 `SearchArticles`，`Limit = 10`、`include_guidance = true`，`rerank` 依設定 `Canon:Rerank`（預設關）。只檢索一次。
3. **ground**：依檢索順序過濾不相關條文，最多 8 筆，編為 `L1`、`L2`…。代號由程式指派。
4. **assess**：沒有任何達標條文才拒答；否則回 `Evidence` 與信心度。

### 相關性與信心度

條文通過下界的條件（任一）：語意相似度 ≥ `SemanticFloor`、字面分數 ≥ `LexicalFloor`、或有函釋解釋它（`GuidanceDocuments > 0`）。下界與 `platform` 共用（見 [ServiceDefaults](../libraries/dotnet-service-defaults.md)）；高信心線是本服務自有：語意 ≥ `HighConfidenceSemantic`，或字面 ≥ 下界的 1.5 倍。只靠函釋入選的條文不算高信心。啟動時驗證這些值，缺鍵即啟動失敗。

### 拒答原因

| 原因 | 條件 |
|------|------|
| `MISSING_INPUT` | 問句空白 |
| `LOCAL_LAW_UNCOVERED` | 沒有達標條文，且問句含「自治條例」「自治法規」「自治規則」「地方加嚴」 |
| `NO_EVIDENCE` | 檢索無任何結果 |
| `OUT_OF_SCOPE` | 有結果但皆未達標 |

有達標條文時一律作答，即使問句提到地方法規。只點名縣市不改變拒答原因，只影響指標標籤。

## 失敗處理與期限

`canon` 的 `RpcException` 不攔截，狀態與 trailer 原樣轉出，呼叫端仍能分辨參數錯誤與可重試的不可用。呼叫端的期限與取消經 call context propagation 傳到 `canon`，與自己的 `Canon:Timeout`（預設設定 5 秒）取小者。服務不設並行上限，容量由 `canon` 把關。

## 主機與生命週期

- 只用 HTTP/2（叢集內明文 h2c）。
- 收到 `SIGTERM`：`Draining` 先讓 health 回 `NOT_SERVING` 並等 3 秒再停 Kestrel；`ShutdownTimeout` 為 25 秒。
- health 只反映排空狀態，不查 `canon`。
- 指標：`rpc.server.call.duration` 與 `envcite.consult.ground.outcomes`，見[可觀測性](../operations/observability.md)。

## 設定

環境變數以 `ENVCITE_` 前綴，如 `ENVCITE_Canon__Address`。主要區段：`Canon`（`Address`、`Timeout`、`Rerank`）、`Relevance`。

## 測試

`dotnet test` 不需外部服務：`canon` 以行程內的 gRPC fake（`FakeCanonServer`）取代。`GroundingTests` 守管線規則，`GroundServiceTests` 守契約行為（租戶、來源、狀態轉出、期限傳遞）。
