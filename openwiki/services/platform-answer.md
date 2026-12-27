---
type: service
title: platform 有依據回答、入口與 MCP
description: platform 的可選回答管線與引用核驗、結論區塊、入口對話紀錄的隱私，以及包裝同一批閘道的 MCP 工具。
tags: [platform, answer, grounded-answer, mcp, conversations, privacy]
verified:
  - by: openwiki/0.11.0
    at: 2026-12-27T05:05:43.693Z
sources:
  - id: openwiki-source-de1f6ae2bedc06934ec68949
    resource: repo://services/platform/src/EnvCite.Platform.Api/Mcp/PlatformMcp.cs
  - id: openwiki-source-f144115681c226c4bc47380f
    resource: repo://services/platform/src/EnvCite.Platform.Api/PlatformPipeline.cs
  - id: openwiki-source-74ea74819e6e5b0e4c00a818
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Canon/Mcp/CanonMcpTools.cs
  - id: openwiki-source-f75d29c8b3a125eab92f298f
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Consult/ConclusionAssembly.cs
  - id: openwiki-source-2b756b24f3775b9827f65474
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Consult/ConsultModule.cs
  - id: openwiki-source-fbe0ffbcae761167a1c04cf3
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Consult/GroundedAnswerer.cs
  - id: openwiki-source-97640f204a3daf9e0a8f916d
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Consult/Mcp/ConsultMcpTools.cs
  - id: openwiki-source-4722df2450239b3d62935544
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Conversations/AskService.cs
  - id: openwiki-source-76e54bed8ba9e643e60054d7
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Conversations/ConversationHistory.cs
  - id: openwiki-source-da0c828d0e1b19864a360bd0
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Conversations/ConversationRetention.cs
  - id: openwiki-source-ce9e7b90f85c3291df70a0a8
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Conversations/ConversationsModule.cs
  - id: openwiki-source-889ee1d85964c0cfdd456553
    resource: repo://services/platform/tests/EnvCite.Platform.Tests/AskServiceTests.cs
generated: { by: "claude-code", at: "2026-12-27T05:05:43.693Z" }
---

# platform 有依據回答、入口與 MCP

本頁說明 [platform](platform.md) 中超出 REST 資料端點的部分。取證據的下游行為見 [consult](consult.md)，端到端流程見[接地流程](../workflows/grounding.md)。

## 回答管線（`GroundedAnswerer`）

回答功能由 `Platform:Answer:Enabled` 控制，預設關閉；開啟時必須設定 OpenAI 相容的 `Endpoint`、`ApiKey` 與 `Model`。關閉時 `GroundedAnswerer` 回 `answer.not_configured` 類的不可用結果。

流程是循序的 `await`：

1. **rewrite**（有前文才做）：把追問改寫成獨立問句。改寫結果只用於取證據，作答仍用使用者原句；失敗或結果太長就退回原句。
2. **ground**：呼叫 `consult`。`consult` 拒答即為最終結果，不呼叫模型。
3. **reason**（可省略）：見下節。
4. **write**：模型以 JSON Schema、溫度 0 只根據證據作答。
5. **verify**：程式核驗結構與每個引用代號。

前文不是證據：送入模型前只留使用者與助理訊息、移除 `[L1]` 類代號、截斷並限制輪數。

### 核驗與拒答原因

任何區塊引用了證據集外的代號、缺少必要引用或結構無效，整份回答作廢成拒答。原因區分：

| reason | 意義 |
|--------|------|
| `no_authority`、`out_of_scope`、`missing_input`、`local_law_uncovered` | `consult` 的拒答 |
| `insufficient_evidence` | 有法源但模型判定不足；仍帶 `Sources` |
| `empty_answer`、`invalid_structure`、`unverified_citation` | 模型輸出未通過核驗；不帶法源 |

模型端點失敗回「模型不可用」的結果；日誌只記例外型別與狀態碼，不記問題與回應。

## 案件結論區塊

僅在租戶啟用規範推論模組且 `Platform:Answer:Reasoning` 開啟時執行：從問句抽取明說的事實，交給 [canon 推理](canon-reasoning.md)，行為日與裁處日取同一天（使用者所選日期，否則今日並標為假設）。

- 結論只由 `ConclusionAssembly` 填寫；所依條文不在本次證據內的結論與「不適用」不列，只計數。
- 給模型的結論段不含結論用語；模型說明若下了結論或引用不存在的結論編號，整段說明丟棄，結論區塊保留。
- 模型回傳的 `ConclusionBlock` 一律忽略。
- 抽取或推論失敗時照常回答，只是沒有結論區塊。

## 計量與指標

`consult.ground` 在取得回應（含拒答）時記一次；作答記 `consult.answer`，模型 token 依端點回報另記 `llm.tokens.input`／`llm.tokens.output`，沒回報就不記。作答結果指標見[可觀測性](../operations/observability.md)。

## 入口問答與對話紀錄

入口頁面透過 singleton 的 `IAskService`，每個操作開一個綁定呼叫者租戶的 scope。租戶只取自入口成員 claim；非入口成員視為沒有方案。有方案時，依模組與租戶同意決定走 AI 回答或只列條文的搜尋。

對話紀錄的隱私：

- 讀寫一律以作者的 user id 過濾；帶別人的對話 id 續問只會另開一串，不透露其存在。
- 超過 `Platform:ConversationHistory:RetentionDays`（預設 90）未更新的對話由背景服務每小時刪除。

營運者後台 `/ui` 與客戶入口 `/portal` 由 `MapPlatformWeb` 掛載，不在 `/v2` 的 API key 與限流群組內。

## MCP 入口

`/v2/mcp`（Streamable HTTP、無狀態），由 `Platform:Mcp:Enabled` 控制，預設不掛。它掛在 `/v2` 的付費群組內，繼承 API key、方案檢查與租戶限流；帶 `Origin` 而不在 `AllowedOrigins` 的請求在驗證前即回 403。

| 類型 | 名稱 |
|------|------|
| tool | `search_articles`、`get_law`、`list_articles`、`evaluate_reasoning`、`ground_question` |
| resource | `envcite://laws/{jurisdiction}/{idScheme}/{localId}` |
| prompt | `grounded_answer` |

工具與 REST 共用同一批實作（`ILawSearch`、`CanonGateway`、`ConsultGateway`），預期失敗以 `McpException` 回報。`ground_question` 不呼叫 platform 的模型，由代理自己的模型作答。

## 測試

`services/platform/tests/EnvCite.Platform.Tests/AskServiceTests.cs` 守住：拒答不呼叫模型、引用核驗、追問改寫、只計本租戶用量、對話僅屬作者、問題文字不進日誌。
