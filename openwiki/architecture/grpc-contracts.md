---
type: architecture
title: gRPC 契約與 buf 相容性
description: envcite.canon.v1 與 envcite.consult.v3 的服務邊界、metadata、LawIdentifier／as_of 語意、google.rpc.ErrorInfo、WIRE_JSON 相容規則與產生碼流程。
tags: [grpc, protobuf, buf, contracts, error-model]
verified:
  - by: openwiki/0.11.0
    at: 2026-12-27T05:05:43.693Z
sources:
  - id: openwiki-source-164e2da859b5277df81c7d94
    resource: repo://.github/workflows/ci.yml
  - id: openwiki-source-8cd735782fbb7086ca98db19
    resource: repo://buf.yaml
  - id: openwiki-source-e9312aa283bd48520d481169
    resource: repo://ci/check-proto.sh
  - id: openwiki-source-8eb2bcb8582ee8acbd6f5439
    resource: repo://ci/check-regenerated.sh
  - id: openwiki-source-4031a5956366bf05b1b2f48d
    resource: repo://ci/detect-changes.sh
  - id: openwiki-source-2ad9b2e1c46892717ec70036
    resource: repo://libs/python/envcite-proto/scripts/generate.sh
  - id: openwiki-source-671e9eb401be9f774bd19ae3
    resource: repo://proto/envcite/canon/v1/canon.proto
  - id: openwiki-source-76b162f379f759a3e40b897a
    resource: repo://proto/envcite/canon/v1/reasoning.proto
  - id: openwiki-source-2e062143d26a5d7990d757ac
    resource: repo://proto/envcite/consult/v3/consult.proto
  - id: openwiki-source-daf70c189039d3bbdc74e558
    resource: repo://proto/README.md
  - id: openwiki-source-31452e14fd8dbdd3e63b8944
    resource: repo://services/canon/src/canon/endpoints/common.py
  - id: openwiki-source-8930ed5a74f59d1bee3635e3
    resource: repo://services/canon/src/canon/errors.py
  - id: openwiki-source-c4bd6d6ce420aeb4f96eb3b0
    resource: repo://services/consult/src/EnvCite.Consult/ConsultationGrpcService.cs
  - id: openwiki-source-c63e58a9d8557dd059caaca9
    resource: repo://services/consult/src/EnvCite.Consult/EnvCite.Consult.csproj
  - id: openwiki-source-a4591d64106718934107ec05
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Consult/EnvCite.Platform.Modules.Consult.csproj
  - id: openwiki-source-0815c5f552e58b01b7343a05
    resource: repo://services/platform/src/EnvCite.Platform.SharedKernel/PlatformGrpcClient.cs
generated: { by: "claude-code", at: "2026-12-27T05:05:43.693Z" }
---

# gRPC 契約與 buf 相容性（gRPC contracts, buf compatibility）

`proto/` 是單一 `buf` module，也是服務間 API 的唯一來源。欄位語意寫在 `.proto` 註解，跨服務組合寫在 `proto/README.md`。整體拓撲見[系統總覽](overview.md)。

## 套件與服務（packages and services）

| 套件 | gRPC service | 實作者 | 性質 |
|------|--------------|--------|------|
| `envcite.canon.v1` | `CanonService`、`ReasoningService` | [canon](../services/canon.md) | 共享語料，資料不分租戶 |
| `envcite.consult.v3` | `ConsultationService` | [consult](../services/consult.md) | 租戶隔離 |

- `CanonService`：`GetLaw`、`ListArticles`、`SearchArticles`、`ListInvalidations`、`ListLaws`、`GetLawGraph`、`GetArticleByIri`。
- `ReasoningService`：`ListStatements`、`Evaluate`、`ExtractFacts`。結論一律只是「候選」；沒有已確認標註時 verdict 清單為空。
- `ConsultationService`：只有 `Ground`，回傳 `evidence` 或 `refused` 兩者之一。服務本身不執行語言模型；把證據寫成散文與核驗引用代號是呼叫端責任。流程見[接地流程](../workflows/grounding.md)。

`consult.proto` 匯入 `canon.proto`，讓 `Citation.law_identifier` 重用 `envcite.canon.v1.LawIdentifier`。

## 呼叫端信任邊界與 metadata

服務**不驗證 gRPC 呼叫端**；只允許指定服務呼叫是部署環境的責任。

| metadata key | `canon` | `consult` |
|--------------|---------|-----------|
| `x-tenant-id` | 選填，只用於日誌 | 必填；缺少回 `INVALID_ARGUMENT` |
| `x-request-id` | 選填，只用於日誌 | 選填，只用於日誌 |

`platform` 的 typed client 以 call credentials 自動附加兩者：`x-request-id` 取目前的 trace id，`x-tenant-id` 取 Finbuckle 租戶 context。

## 法規識別與時間點（LawIdentifier, as_of）

`LawIdentifier` 是複合自然鍵 `(jurisdiction, id_scheme, local_id)`，三欄皆必填、沒有預設值。缺欄為 `EMPTY`，值不在封閉集合為 `UNKNOWN_VALUE`。`id_scheme` 有 `moj_pcode`（只配 `TW-CENTRAL`）與 `local_glrs`（只配縣市）；地方法規是契約預留，沒有取得來源。

`as_of` 是 ISO 8601 日期，指定「依哪一天施行的版本解析」，空字串表示現行。沒有版本涵蓋該日時回 `NOT_FOUND`，**不會退回現行文字**。

## 錯誤模型（google.rpc.ErrorInfo）

`canon` 的領域錯誤由 `maps_errors` 在 servicer 邊界統一轉成 gRPC 狀態：一個 `ErrorInfo`（`domain = "canon.envcite"`、`reason` 為 `UPPER_SNAKE_CASE`），欄位違規另加 `google.rpc.BadRequest`，且一次回報全部違規。呼叫端依 `reason` 分流，不解析訊息字串。

| `reason` | 狀態碼 |
|----------|--------|
| `INVALID_REQUEST` | `INVALID_ARGUMENT` |
| `LAW_NOT_FOUND`、`AS_OF_NOT_COVERED` | `NOT_FOUND` |
| `BUSY` | `RESOURCE_EXHAUSTED` |
| `EVALUATION_TIMEOUT`、`READ_TIMEOUT` | `DEADLINE_EXCEEDED` |
| `EXTRACTOR_NOT_CONFIGURED` | `FAILED_PRECONDITION` |
| `EXTRACTION_UNAVAILABLE` | `UNAVAILABLE` |

`consult` 自己產生的兩種參數錯誤（缺 `x-tenant-id`、不認得的 `sources`）是只帶訊息的 `RpcException`。它呼叫 `canon` 得到的 `RpcException` 則不攔截，狀態與 trailer 原樣回給呼叫端，讓呼叫端仍能分辨參數錯誤與可重試的不可用。

`platform` 端則依狀態碼（不是 `reason`）對映成 `Outcome`：`NotFound`、`InvalidArgument`、`ResourceExhausted`、`Unavailable`／`DeadlineExceeded` 各走一條分支。

拒答（`Refused`）不是錯誤：`NO_EVIDENCE`、`OUT_OF_SCOPE`、`MISSING_INPUT`、`LOCAL_LAW_UNCOVERED` 是正常回應，呼叫端不重試。

指標與日誌的約定見[可觀測性](../operations/observability.md)。

## 相容性（buf lint, WIRE_JSON breaking）

`buf.yaml` 使用 `STANDARD` lint 與 `WIRE_JSON` breaking 規則：守線路格式與 JSON 相容。所有用戶端都在本倉庫、與契約同一個 PR 重新產生。刪欄位要用 `reserved` 保留號碼與名稱（例如 `Law` 的 6–10）。破壞性變更開新套件版本。

`ci/check-proto.sh <基準分支>` 先跑 `buf lint`，再 fetch 基準分支並以其 commit 執行 `buf breaking`。基準分支沒有 `buf.yaml` 時明示跳過；fetch 失敗則整個腳本失敗。CI 的 `buf` 版本由 workflow 的 `BUF_VERSION` 指定，見 [CI](../operations/ci.md)。

## 產生碼（generated code）

- **Python**：`libs/python/envcite-proto` 的產生碼提交進版控、不手改。`scripts/generate.sh` 先刪掉舊產出（避免孤兒檔）再對所有 `.proto` 執行 `grpc_tools.protoc`（含 mypy stubs）。CI 以 `ci/check-regenerated.sh` 重新產生並比對，不一致即失敗。
- **.NET**：`csproj` 的 `<Protobuf>` 直接指向倉庫根 `proto/`，建置時由 Grpc.Tools 產生，不提交。`platform` 的 Consult 模組匯入 `canon.proto` 但設 `CompileOutputs="false"`，避免重複產生型別。

## 改契約時（change checklist）

1. 改 `proto/envcite/**` 與欄位註解；跨服務接法改 `proto/README.md`。
2. 執行 `libs/python/envcite-proto/scripts/generate.sh`，產生碼同一個 PR 提交。
3. 確認 `buf lint` 與 `buf breaking` 通過；受影響的 `canon`、`consult`、`platform` 測試也要通過。`proto/` 變動會觸發這三者的 CI 路徑分流。
