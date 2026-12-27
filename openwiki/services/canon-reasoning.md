---
type: service-subsystem
title: canon 標註、驗證與推論
description: 無人工審核的抽取與驗證閘門、只讓已確認陳述參與的 clingo 推論（Evaluate）、ExtractFacts 的不信任模型輸出，以及候選結論語意。
tags: [canon, annotation, verification, reasoning, clingo, extract-facts]
verified:
  - by: openwiki/0.11.0
    at: 2026-12-27T05:05:43.693Z
sources:
  - id: openwiki-source-76b162f379f759a3e40b897a
    resource: repo://proto/envcite/canon/v1/reasoning.proto
  - id: openwiki-source-da2332fd6e5a5114d6580a1d
    resource: repo://services/canon/migrations/0001_baseline.sql
  - id: openwiki-source-c4d0a903939575f7041d6085
    resource: repo://services/canon/src/canon/case_facts.py
  - id: openwiki-source-20b14b60713bc17e127da4c8
    resource: repo://services/canon/src/canon/reasoning_service.py
  - id: openwiki-source-84db283113d44e08677e9342
    resource: repo://services/canon/src/canon/reasoning/engine.py
  - id: openwiki-source-b0a1bdc19b76a5ed9f42256c
    resource: repo://services/canon/src/canon/reasoning/transition.py
  - id: openwiki-source-efacee561bf6ae0e81ae2c31
    resource: repo://services/canon/src/canon/verification/methods.py
  - id: openwiki-source-5272ed1c0cfd183252cef810
    resource: repo://services/canon/src/canon/verification/pipeline.py
  - id: openwiki-source-9aa5e0f1bbc35e094bdbbe45
    resource: repo://services/canon/src/canon/verification/run.py
  - id: openwiki-source-c7bccd1ba548f877d32b7d03
    resource: repo://services/canon/src/canon/verification/selection.py
generated: { by: "claude-code", at: "2026-12-27T05:05:43.693Z" }
---

# canon 標註、驗證與推論（annotation, verification, reasoning）

服務總覽見 [canon](canon.md)；語料與檢索見 [canon 語料](canon-corpus.md)；訊息定義見 [gRPC 契約](../architecture/grpc-contracts.md)。

## 管線（pipeline）

全程無人：抽取 → 驗證 → 接受。重跑冪等：同抽取者與版本已抽過的單元不再抽，已有定論的閘門不再跑。`canon pipeline` 以 PostgreSQL 諮詢鎖保證同時只跑一個。

陳述以 `extracted` 進入。閘門分兩類：

- **確定性閘門**（預設）：`numbers`、`references`、`executable`、`proviso`。不呼叫模型。
- **模型閘門**：round-trip、獨立案例、評審團等。模型沒回答或不足合格驗證者時記 `inconclusive`，不駁回也不中斷。

### 接受政策（annotation.settle）

`settle` 是資料庫的 `SECURITY DEFINER` 函式，只看驗證紀錄：

- 任一方法最近一次為 `fail`，或它處罰的陳述已被拒絕 → `rejected`。
- 所有必要方法最近一次為 `pass` 或 `not_applicable`、其中至少一個 `pass`，且（若是罰則）被處罰陳述已 `confirmed` → `confirmed`。
- 每次狀態變更另記一列 `policy` 驗證紀錄。

接受一批可能使另一批的 `inconclusive` 變得可判定，因此 `pipeline.settle` 重複到沒有進展（最多 5 輪）。

**只有 `confirmed` 或規則推導（`rule`）的陳述參與推論。** 沒有確認的標註時所有 verdict 清單為空。

## 推論（Evaluate）

推論引擎是 clingo 上的通用 `rules.lp`，**不含任何法條**，陳述是資料。結論都是**候選**（違反、合規、附條件、被排除、不適用、無法判定），缺漏事實、需判斷要件、衝突與罰則競合分開回報；罰鍰只給區間，不代裁量。

法律變更（行政罰法第 5 條）：`evaluate_across` 列出行為日到裁處日之間每一組不同的陳述並各自推論，不替呼叫端挑「最有利」；語料沒有當日版本的法規列在 `uncovered_laws`，不可解讀為「當時沒有規定」。

行政規則與行政法院裁判以裁處日為準附在結果旁，不進前提。

### 服務面保護

- `Evaluate` 同時最多 2 個，`ExtractFacts` 最多 3 個；期限內拿不到名額回 `RESOURCE_EXHAUSTED`（`BUSY`）。
- 查詢超過期限回 `DEADLINE_EXCEEDED`（`EVALUATION_TIMEOUT`）。
- 欄位錯誤一次全部回報；`conduct_on` 晚於 `decided_on` 為 `DATE_ORDER`。
- 日誌只記事實個數。

## ExtractFacts

把問句裡明說的事實對到概念代碼，可直接放進 `EvaluateRequest.facts`。

1. 詞彙是當日有效、已確認陳述的可陳述要件（旗標與數值），快取 300 秒；空詞彙不呼叫模型（`candidates = 0`）。
2. 詞彙超過 12 個概念時，以嵌入檢索挑與問句最近的候選；沒有嵌入端點則失敗。
3. 模型逐概念回「有／沒有／沒說」並附問句原文片段。
4. **程式檢查**：概念在候選集、型別相符、片段確實在問句、數字在問句（中文數字先轉阿拉伯數字）。不通過就丟棄，不補值。

失敗分流：未設抽取模型 → `FAILED_PRECONDITION`（`EXTRACTOR_NOT_CONFIGURED`）；模型或嵌入失敗 → `UNAVAILABLE`（`EXTRACTION_UNAVAILABLE`）；名額滿 → `BUSY`。問句長度上限 2,000 字，日誌只記字數。呼叫端退回沒有案件事實的做法，見 [platform 作答](platform-answer.md)。

## 測試與修改

`tests/test_reasoning*.py`、`test_grpc_reasoning.py`、`test_verification_pipeline.py`。修改 `rules.lp` 必須跑推論測試。
