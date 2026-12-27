---
type: quickstart
title: 快速入門 Quickstart
description: 依任務找到對應的 wiki 頁面與倉庫真值文件。
tags: [quickstart, navigation, envcite, monorepo]
verified:
  - by: openwiki/0.11.0
    at: 2026-12-27T05:05:43.693Z
sources:
  - id: openwiki-source-f317ee207e1653d2033c81a4
    resource: repo://CONTRIBUTING.md
  - id: openwiki-source-daf70c189039d3bbdc74e558
    resource: repo://proto/README.md
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
generated: { by: "claude-code", at: "2026-12-27T05:05:43.693Z" }
---

# 快速入門（Quickstart）

EnvCite 做臺灣環境知識的檢索與引用接地：把可引用的材料收成封閉證據集交給呼叫端，證據不足時拒答。對外只有 `platform` 的 REST 與 MCP；服務之間走 gRPC。先看[架構總覽](architecture/overview.md)。

## 依任務找頁面

| 我想… | 先讀 |
|-------|------|
| 了解一次接地請求怎麼走 | [接地請求與證據集](workflows/grounding.md) |
| 改可答性、引用代號、拒答原因 | [consult 接地服務](services/consult.md) |
| 改 API key、方案、限流、計量、`/v2` 端點 | [platform 控制平面](services/platform.md) |
| 改有依據回答、入口對話、MCP | [platform 回答與 MCP](services/platform-answer.md) |
| 了解 canon 的整體與 RPC | [canon 服務](services/canon.md) |
| 改法規匯入、語料或檢索 | [canon 語料與檢索](services/canon-corpus.md) |
| 改標註與推論 | [canon 推理](services/canon-reasoning.md) |
| 改 `.proto` 契約 | [gRPC 契約](architecture/grpc-contracts.md) |
| 改 .NET 共用主機設定 | [dotnet ServiceDefaults](libraries/dotnet-service-defaults.md) |
| 改 Python 共用套件 | [Python 套件](libraries/python.md) |
| 加指標、追蹤或健康檢查 | [可觀測性](operations/observability.md) |
| 改 CI 或部署映像流程 | [CI](operations/ci.md) |

## 倉庫配置

`services/{platform,consult,canon}` 各自獨立部署；`proto/` 是 gRPC 契約唯一真值；`libs/dotnet/`、`libs/python/` 是倉庫內共用程式碼。

## 真值文件

| 主題 | 位置 |
|------|------|
| 目錄與服務入口 | [`README.md`](../README.md) |
| 代理作業規範與安全規則 | [`AGENTS.md`](../AGENTS.md)（各服務另有巢狀 `AGENTS.md`，該樹內以它為準） |
| 本機開發、資料庫、帳號、升級版本 | [`CONTRIBUTING.md`](../CONTRIBUTING.md) |
| 呼叫端接法 | [`proto/README.md`](../proto/README.md) |
| 環境變數與機密來源 | [`CONFIGURATION.md`](../CONFIGURATION.md) |

本 wiki 與原始碼或測試不一致時，以原始碼與測試為準。

## 常用指令

在各服務目錄執行：

| 動作 | platform、consult | canon |
|------|-------------------|-------|
| 測試 | `dotnet test` | `uv run python -m pytest` |
| Lint | `dotnet format --verify-no-changes` | `uv run ruff check .` |
| 型別檢查 | `dotnet build` | `uv run python -m mypy src tests` |

本機伺服器用 `wt canon`、`wt consult`、`wt platform`（canon 先啟動）。不在 `main` 上改動或提交，經 pull request 合併。
