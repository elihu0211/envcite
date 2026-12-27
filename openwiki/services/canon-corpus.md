---
type: service-subsystem
title: canon 語料、檢索與投影
description: canon sync 匯入與歷史回推、字面加語意的混合檢索、分詞器藍綠切換、as_of、函釋與行政法院裁判附掛、精排降級。
tags: [canon, retrieval, hybrid-search, projection, rerank]
verified:
  - by: openwiki/0.11.0
    at: 2026-12-27T05:05:43.693Z
sources:
  - id: openwiki-source-671e9eb401be9f774bd19ae3
    resource: repo://proto/envcite/canon/v1/canon.proto
  - id: openwiki-source-76b162f379f759a3e40b897a
    resource: repo://proto/envcite/canon/v1/reasoning.proto
  - id: openwiki-source-74ef7d1ae8cc2000813a710e
    resource: repo://services/canon/src/canon/cli.py
  - id: openwiki-source-41b90e776547e7f2ef9c45c6
    resource: repo://services/canon/src/canon/endpoints/search.py
  - id: openwiki-source-7910b4c09f7d8d629dacc363
    resource: repo://services/canon/src/canon/law/backfill/__init__.py
  - id: openwiki-source-f34f16dce6f38dcd2597aab0
    resource: repo://services/canon/src/canon/law/backfill/models.py
  - id: openwiki-source-3cfffc9a7c6a95717335375e
    resource: repo://services/canon/src/canon/projection.py
  - id: openwiki-source-fecf9d1ec7e94b15fb178c72
    resource: repo://services/canon/src/canon/reranking.py
  - id: openwiki-source-07fa0f911dbcd91cee9692b0
    resource: repo://services/canon/src/canon/settings.py
  - id: openwiki-source-6338fecc94b9634cd5b4e64d
    resource: repo://services/canon/src/canon/store/retrieval.py
  - id: openwiki-source-f69eb75a87877843c85a7dd6
    resource: repo://services/canon/src/canon/sync.py
  - id: openwiki-source-93a8b9620fd29d8cf51254e9
    resource: repo://services/canon/src/canon/vocabulary.py
  - id: openwiki-source-01b64665901f939f7bac91ca
    resource: repo://services/canon/tests/test_search.py
generated: { by: "claude-code", at: "2026-12-27T05:05:43.693Z" }
---

# canon 語料、檢索與投影（corpus, retrieval, projection）

服務總覽見 [canon](canon.md)；推論見 [canon 推論](canon-reasoning.md)。

## 匯入週期（canon sync）

`canon sync <來源>` 依序執行四步，各步冪等、每次全跑，任一步失敗即停並 rollback：

1. `acquire`：取得快照。
2. `importer.run`：解析寫入語料。
3. `rules.run`：確定性抽取器（授權依賴 `delegation`、處罰 `violation`）。
4. `projection.rebuild`：重建檢索投影。

結束碼：`0` 成功、`1` 暫時性失敗、`2` 重試無益。下載與嵌入的重試、退避、斷路依 `envcite_jobkit` 政策（`ENVCITE_JOBKIT_*` 可覆寫）。其他排程子指令：`history`（歷史版本回推）、`guidance`（函釋與公報）、`ruling`（違憲裁判）、`judgment`（行政法院裁判）、`annexes`（附表）。

歷史回推把查不到全文的版本記為 `text_status = unavailable`：版本時間軸照樣占位，不以其他版本頂替。

## 檢索投影（projection）

投影是可整個重建的衍生物，以段落內容雜湊為鍵，不指向版本列。分兩表：

- `retrieval.passage_lexical`：字面索引，依分詞器版本分列。
- `retrieval.passage`：嵌入向量，只取決於文字與模型，換分詞器不重算。

### 分詞器藍綠切換（blue-green tokenizer）

分詞器識別碼含詞典（所有版本的法規標題）雜湊，新法規名稱出現就換版。`rebuild` 依序：清掉無人引用的列 → 登記新版本詞典到 `retrieval.tokenizer` → 建字面索引 → 重算詞頻 → 才把 `retrieval.serving` 指過去 → 清掉退場超過寬限期（10 分鐘）或放棄超過 1 天的版本。重建期間舊版本照常服務。

查詢端 `vocabulary.Live` 背景輪詢 `serving`（`ENVCITE_CANON_VOCABULARY_REFRESH_SECONDS`，預設 30 秒），換版時整份替換不可變快照，不需重啟；每個請求取一次快照。詞典切出的識別碼與索引不同（例如分詞演算法已換、投影未重建）時不換版。全新資料庫沒有 `serving` 時用空詞典，字面臂沒有命中。分詞器本身見 [Python 函式庫](../libraries/python.md)。

嵌入按頁 commit，中斷後只補未完成者；批次失敗退避重試，用盡則跳過下次再補；端點設定錯誤使 job 以致命結束碼停止。

## 混合檢索（SearchArticles）

- **兩臂**：字面臂用分詞後的查詢，語意臂用查詢嵌入，以名次倒數融合。沒有嵌入模型、嵌入名額滿或端點失敗時，只用字面臂，查詢不失敗。
- **高頻詞修剪**：段落比例超過 `ENVCITE_CANON_LEXICAL_MAX_DF` 的詞由 `retrieval.prune_terms` 略過。
- **點名法規**：問句含法規名稱時限縮到該法規及依其授權的命令（`retrieval.law_scope`）；範圍內沒有命中則退回全庫。
- **處罰鏈展開**：命中條之後緊接處罰它的罰則條（`retrieval.search_expanded`）。
- **`term_coverage`**：另外回傳，不乘進分數。
- **附表**不出現在搜尋結果。

### as_of

`as_of` 空字串為今日。指定日期沒有有效條文時，`SearchArticles` 回空結果；`GetLaw` 等單一法規查詢回 `NOT_FOUND`，不退回現行文字（見 [gRPC 契約](../architecture/grpc-contracts.md)）。

### 函釋入口（include_guidance）

函釋主旨或內文含每個查詢詞組、且在 `as_of` 有效時，其解釋的條文被併入結果（`guidance_documents` 標件數）。命中函釋占可用函釋比例超過 `ENVCITE_CANON_GUIDANCE_MAX_DF` 時整個查詢不納入。函釋只用來找條文，不是推論前提；行政法院裁判同樣只附在結果旁（`Outcome.court_decisions`、`GetLawGraph.court_decisions`），不改結論。

### 精排與降級（rerank degradation）

請求 `rerank` 且有精排模型（`models.toml` 的 `[reranker]`，無預設值）時，取 `ENVCITE_CANON_RERANK_CANDIDATES`（預設 30）條候選，送 `/rerank`（單批上限 30，共用時間預算，不重試）。名額滿、逾時、端點錯誤或回應不合時，整份退回精排前次序、`rerank_score` 不設，查詢仍成功。函釋帶出但被擠出的條文可再補回。結果計入 `canon.rerank.outcomes`，見[可觀測性](../operations/observability.md)。

## 隱私

搜尋日誌只記查詢字數，不記查詢原文（`test_search.py` 守門）。

## 測試

`tests/test_projection.py`（分詞器換版、增量重建）、`test_hybrid.py`（兩臂、嵌入失敗降級）、`test_guidance_search.py`、`test_search.py`。調整檢索參數前用 `tools/golden_retrieval_eval.py` 在開發集量測。下游用法見[接地流程](../workflows/grounding.md)。
