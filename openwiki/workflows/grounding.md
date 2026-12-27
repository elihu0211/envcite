---
type: workflow
title: 接地請求與證據集 Grounding
description: POST /v2/ground 端到端流程：platform、consult、canon 的分工、封閉引用代號、拒答語意與呼叫端的核驗責任。
tags: [grounding, ground, citations, refusal, workflow, grpc]
verified:
  - by: openwiki/0.11.0
    at: 2026-12-27T05:05:43.693Z
sources:
  - id: openwiki-source-2e062143d26a5d7990d757ac
    resource: repo://proto/envcite/consult/v3/consult.proto
  - id: openwiki-source-daf70c189039d3bbdc74e558
    resource: repo://proto/README.md
  - id: openwiki-source-8072d19f4e528862497b73a1
    resource: repo://services/consult/tests/EnvCite.Consult.Tests/GroundingTests.cs
  - id: openwiki-source-8ae6188b82ac24f8a9783679
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Consult/ConsultEndpoints.cs
  - id: openwiki-source-fbe0ffbcae761167a1c04cf3
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Consult/GroundedAnswerer.cs
generated: { by: "claude-code", at: "2026-12-27T05:05:43.693Z" }
---

# 接地請求與證據集（Grounding）

接地（grounding）是為一個問句備妥「可以引用什麼」的封閉證據集，或明確拒答。這條路徑不生成任何散文。

```mermaid
sequenceDiagram
    autonumber
    participant C as 用戶端
    participant P as platform
    participant K as consult
    participant O as canon
    C->>P: POST /v2/ground（API key）
    P->>P: 認證、方案、限流、模組
    P->>K: Ground（x-tenant-id）
    K->>O: SearchArticles
    O-->>K: 候選條文
    K->>K: 過濾、指派 L1…Ln、判定可答
    K-->>P: evidence 或 refused
    P->>P: 計量
    P-->>C: 200
```

## 各段職責

| 階段 | 服務 | 做什麼 | 詳見 |
|------|------|--------|------|
| 入口 | platform | 認證與配額、冪等、把 `pointInTime` 對映為 `as_of`、計量 | [platform](../services/platform.md) |
| 判定 | consult | 單次檢索、相關性下界、指派代號、拒答原因、信心度 | [consult](../services/consult.md) |
| 檢索 | canon | `as_of` 當日有效條文的混合檢索 | [canon 語料與檢索](../services/canon-corpus.md) |

契約定義在 `proto/envcite/consult/v3/consult.proto`，見 [gRPC 契約](../architecture/grpc-contracts.md)。

## 回應

`GroundResponse` 恰設定 `evidence` 或 `refused` 其一。

**evidence**：最多 8 筆，依相關度排序。每筆有 `code`、`iri`、`label`、`text`。代號由程式依序指派，不由模型產生，只在單次回應內有效。REST 層以 `authorities` 呈現，`confidence` 對映為 `basis`：`HIGH` 是 `direct`，`LOW` 是 `indirect`（仍可作答，但應說明依據是間接的）。

**refused**：拒答是成功結果（REST 回 `200`、照常計量），不重試。

| gRPC reason | REST reason |
|-------------|-------------|
| `REASON_NO_EVIDENCE` | `no_authority` |
| `REASON_OUT_OF_SCOPE` | `out_of_scope` |
| `REASON_MISSING_INPUT` | `missing_input` |
| `REASON_LOCAL_LAW_UNCOVERED` | `local_law_uncovered` |

`local_law_uncovered` 表示問的是地方自治法規而語料只涵蓋中央法規，不可呈現為「沒有相關規定」。

錯誤（參數不合法、下游不可用）與拒答分開：`consult` 原樣轉出 `canon` 的狀態碼，platform 對映為 `400` 或 `503`。

## 呼叫端的語言模型

系統只決定可引用內容與可答性，生成與核驗由呼叫端負責：

1. `Ground` 傳使用者原句，不先改寫。
2. `refused` 時不呼叫模型。
3. Prompt 限定模型只能用清單內的 `[L1]` 類代號。
4. 比對輸出，剝除集合外的代號；剝除後沒有任何引用就視同拒答。
5. 出處以 `iri` 呈現；代號不得持久化。

platform 自己的[有依據回答](../services/platform-answer.md)是這個呼叫端的一個實作，核驗更嚴：任一代號不在證據內就整份作廢。它在有對話前文時會先把追問改寫成獨立問句再取證據，這是針對追問的處理；第一次提問仍傳原句。

## 驗證

`services/consult/tests/EnvCite.Consult.Tests/GroundingTests.cs` 守住代號順序、下界過濾、上限、拒答原因分流與信心度。
