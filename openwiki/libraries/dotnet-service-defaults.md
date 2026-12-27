---
type: library
title: .NET 共用庫 EnvCite.ServiceDefaults
description: consult 與 platform 共用的主機預設：ISectionOptions 設定繫結、ENVCITE_ 環境變數、內部 gRPC client、RED 指標、相關性下界與 OpenTelemetry。
tags: [dotnet, grpc-client, configuration, telemetry, relevance-floors]
verified:
  - by: openwiki/0.11.0
    at: 2026-12-27T05:05:43.693Z
sources:
  - id: openwiki-source-91c0b8269686f08ebff50175
    resource: repo://libs/dotnet/EnvCite.ServiceDefaults/GrpcClientMetrics.cs
  - id: openwiki-source-7cf8c944bbe250504f49503d
    resource: repo://libs/dotnet/EnvCite.ServiceDefaults/InternalGrpcClient.cs
  - id: openwiki-source-9a97c714649718ad0e63787c
    resource: repo://libs/dotnet/EnvCite.ServiceDefaults/RelevanceFloors.cs
  - id: openwiki-source-16448eeb1948b342fecc67fd
    resource: repo://libs/dotnet/EnvCite.ServiceDefaults/RpcMetrics.cs
  - id: openwiki-source-99cb780b5e3582527f48c397
    resource: repo://libs/dotnet/EnvCite.ServiceDefaults/SectionOptions.cs
  - id: openwiki-source-a344bb3b05898285a6d0d9df
    resource: repo://libs/dotnet/EnvCite.ServiceDefaults/ServiceEnvironment.cs
  - id: openwiki-source-903ce30a8f2180580606c06e
    resource: repo://libs/dotnet/EnvCite.ServiceDefaults/Telemetry.cs
  - id: openwiki-source-26761c555148a647f66c2b12
    resource: repo://services/canon/tools/threshold_calibration.py
  - id: openwiki-source-6aaa477fb2b1859f3d5d471e
    resource: repo://services/consult/src/EnvCite.Consult/Program.cs
  - id: openwiki-source-47ef857cb4d3e2a79cb739cd
    resource: repo://services/platform/src/EnvCite.Platform.Api/Program.cs
generated: { by: "claude-code", at: "2026-12-27T05:05:43.693Z" }
---

# .NET 共用庫 EnvCite.ServiceDefaults（service defaults）

位置 `libs/dotnet/EnvCite.ServiceDefaults`。由 [consult](../services/consult.md) 與 [platform](../services/platform.md)（經 `SharedKernel`）引用。

## 設定繫結（ISectionOptions）

每個設定群組型別實作 `ISectionOptions`，自己宣告 `SectionName`。讀設定只有一個入口 `AddSectionOptions<T>()`：繫結區段並在**主機啟動時**驗證（`ValidateOnStart`），設定錯誤時服務起不來，而不是在第一個請求才失敗。需要規則時用 `AddSectionOptions<T, TValidator>()`；validator 以 `TryAddEnumerable` 註冊，多個模組要同一份設定也只註冊一次。

## 環境變數（ENVCITE_ 前綴）

`AddServiceEnvironment()` 以帶前綴的來源取代預設環境變數來源：`ENVCITE_Platform__DefaultPlan` 對應 `Platform:DefaultPlan`；不帶前綴的變數不進設定。唯一例外是 `OTEL_*`，鍵名原樣保留。

## 內部 gRPC client（InternalGrpcClient）

`AddInternalGrpcClient<TClient, TOptions>()` 統一處理：

- **位址與逾時**：`Address`（叢集內 `dns:///<headless service>:<port>`）須為絕對 URI；`Timeout` 預設 5 秒。沒有自帶 deadline 的呼叫套用 `Timeout`。
- **負載平衡**：`round_robin`，DNS resolver 每 30 秒重新解析。原因是 Kestrel 端沒有 `max_connection_age`，擴容後的 pod 要靠用戶端定期解析才分得到流量。
- **連線**：keepalive ping 60 秒、ping 逾時 20 秒、閒置不回收。這組值必須與 Python 端 `envcite_grpc.connection` 成對調整（見 [Python 函式庫](python.md)）。
- **重試**：最多 3 次、只重試 `UNAVAILABLE`，並有 retry throttling（`MaxTokens = 10`、`TokenRatio = 0.1`）。不重試 `DEADLINE_EXCEEDED` 與 `RESOURCE_EXHAUSTED`。
- **傳輸**：非 `https` 位址使用明文 h2c，並明示允許明文 channel 上的 call credentials。認證授權由部署環境負責。

`consult` 在此之上加 `EnableCallContextPropagation()`，把呼叫端的期限與取消帶到 `canon`。

## RED 指標（RpcMetrics, GrpcClientMetrics）

`GrpcClientMetrics` 是 interceptor，每個一元呼叫記一筆 `rpc.client.call.duration`（秒），耗時含重試。標籤只有 `rpc.system.name`、`rpc.service`、`rpc.method`、`rpc.response.status_code`，皆為有限集合；租戶與案件內容不進指標。需要它是因為 gRPC 失敗在 HTTP 層仍是 200。`RpcMetrics` 的命名約定與 Python 端一致，伺服器端指標由各服務自己掛。

## 遙測（Telemetry）

`AddServiceTelemetry()` 設定追蹤、指標與日誌，探針路徑（`/health`、`/grpc.health.v1.Health`）不進追蹤。只有設了 `OTEL_EXPORTER_OTLP_ENDPOINT` 才匯出。回傳的 builder 讓服務再加自己的來源。跨服務約定見[可觀測性](../operations/observability.md)。

## 相關性下界（RelevanceFloors）

`LexicalFloor` 與 `SemanticFloor` 只寫在內嵌資源 `relevance-floors.json` 一處，`consult` 的證據集與 `platform` 的搜尋頁、`/v2/search` 讀同一份，因為量的是同一個檢索。`AddRelevanceFloors()` 把它加成**優先序最低**的設定來源，appsettings、環境變數與命令列都能覆寫，覆寫值同樣在啟動時驗證。

下界是受評分方式制約的常數（嵌入模型、分詞器、檢索範圍），評分方式改了就要以同一批問句重新量測。`canon` 的 `tools/threshold_calibration.py` 讀同一個 JSON 檔。兩個服務都有 `RelevanceFloorsTests` 守住共用值。

## 修改時注意

- 調整 keepalive、重試節流時，同時檢查 `libs/python/envcite-grpc`。
- 改下界時不要在服務設定檔裡另寫一份預設值。
- 改此庫會觸發 `platform` 與 `consult` 兩邊的 CI（見 [CI](../operations/ci.md)）。
