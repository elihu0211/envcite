---
type: architecture
title: 系統總覽與 Monorepo 邊界
description: 三個獨立部署的服務（platform、consult、canon）、單一 buf module、共用 libs、兩份資料庫，以及依路徑分流的 CI。
tags: [architecture, monorepo, deployment-boundaries, ci-routing]
verified:
  - by: openwiki/0.11.0
    at: 2026-12-27T05:05:43.693Z
sources:
  - id: openwiki-source-4031a5956366bf05b1b2f48d
    resource: repo://ci/detect-changes.sh
  - id: openwiki-source-05ccef8d4cf1698187f20464
    resource: repo://pyproject.toml
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
  - id: openwiki-source-2854d1542dd2542911dbff1d
    resource: repo://services/canon/Dockerfile
  - id: openwiki-source-ac63dbf8931e6186347f9cac
    resource: repo://services/canon/pyproject.toml
  - id: openwiki-source-07fa0f911dbcd91cee9692b0
    resource: repo://services/canon/src/canon/settings.py
  - id: openwiki-source-c63e58a9d8557dd059caaca9
    resource: repo://services/consult/src/EnvCite.Consult/EnvCite.Consult.csproj
  - id: openwiki-source-de1f6ae2bedc06934ec68949
    resource: repo://services/platform/src/EnvCite.Platform.Api/Mcp/PlatformMcp.cs
  - id: openwiki-source-63ffe80b2dcab645e1409f09
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Canon/CanonModule.cs
  - id: openwiki-source-2b756b24f3775b9827f65474
    resource: repo://services/platform/src/EnvCite.Platform.Modules.Consult/ConsultModule.cs
  - id: openwiki-source-765806939e8e26578955692f
    resource: repo://services/platform/src/EnvCite.Platform.SharedKernel/EnvCite.Platform.SharedKernel.csproj
  - id: openwiki-source-7f1ededa9ac321a7418b055c
    resource: repo://services/platform/src/EnvCite.Platform.SharedKernel/PlatformOptions.cs
generated: { by: "claude-code", at: "2026-12-27T05:05:43.693Z" }
---

# 系統總覽與 Monorepo 邊界（system overview, monorepo boundaries）

EnvCite 把可引用的材料收成封閉證據集交給呼叫端，證據不足時拒答；回答由呼叫端的模型生成。倉庫是單一 monorepo，但每個 `services/*` 各自建置映像、獨立部署，各用原生工具（`dotnet`、`uv`）。

## 三個服務（services）

| 服務 | 語言 | 擁有什麼 | 租戶模型 |
|------|------|----------|----------|
| [`platform`](../services/platform.md) | .NET | 唯一對外 REST 介面（`/v2`，含 MCP `/v2/mcp`）、API key、限流、計量、營運者後台與客戶入口 | 多租戶控制平面 |
| [`consult`](../services/consult.md) | .NET | 接地：封閉證據集與可答性判定 | 租戶隔離（`x-tenant-id` 必填） |
| [`canon`](../services/canon.md) | Python | 知識的存放、混合檢索與推論 | 共享、不分租戶 |

呼叫方向只有一種：

```text
用戶端 ──REST──▶ platform ──gRPC──▶ consult ──gRPC──▶ canon
                    └─────────────gRPC──────────────▶ canon
```

- `platform` 以 typed gRPC client 呼叫 `canon`（`CanonService`、`ReasoningService`）與 `consult`（`ConsultationService`）。
- `consult` 呼叫 `canon` 檢索，本身不執行生成模型，也沒有資料庫套件依賴。
- 資料庫有兩份：`platform` 的 PostgreSQL（租戶資料），與 `canon` 的 PostgreSQL（語料與標註，連線字串設定為 `dsn`）。

一次 `Ground` 請求的端到端路徑見[接地流程](../workflows/grounding.md)。

## 共享層（shared layers）

| 路徑 | 內容 | 使用者 |
|------|------|--------|
| `proto/` | 單一 `buf` module，gRPC 契約唯一來源 | 三個服務 |
| `libs/dotnet/EnvCite.ServiceDefaults` | 設定繫結、內部 gRPC client、遙測 | `consult`、`platform`（經 `SharedKernel`） |
| `libs/python/envcite-{grpc,jobkit,proto,segmenter}` | uv workspace 成員，不發佈 | `canon` |

細節見 [gRPC 契約](grpc-contracts.md)、[.NET ServiceDefaults](../libraries/dotnet-service-defaults.md) 與 [Python 函式庫](../libraries/python.md)。

## 建置與版本邊界（build boundaries）

- Python 是根 `pyproject.toml` 定義的 uv workspace（`services/canon` 與 `libs/python/*`），依賴版本由單一 `uv.lock` 統一解析；部署邊界仍成立，因為映像只安裝自己的成員（`uv sync --package canon`）。
- .NET 共用 `global.json`、`Directory.Build.props`、`Directory.Packages.props`、`.editorconfig`。
- 三個服務的 Dockerfile 都以倉庫根為建置情境，以便複製 `proto/` 與 `libs/`。

## CI 分流（path-based routing）

`ci/detect-changes.sh` 依兩個修訂間的路徑差異輸出布林旗標，`ci.yml` 的各 job 以旗標決定是否執行：

- `proto/` 變動會同時打開 `platform`、`consult`、Python 與契約相容性檢查。
- `libs/dotnet/` 與根 .NET 設定同時影響 `platform` 與 `consult`。
- `libs/python/`、`services/canon/` 影響 Python 路徑與 `canon` 映像。
- 改 workflow 或部分建置腳本時，PR 會把相關 job 全部打開；push 到預設分支不會因此重建映像。

新增服務時，需同步新增 job、路徑規則與 `proto` 觸發。完整品質關卡見 [CI 與品質關卡](../operations/ci.md)。

## 要改哪裡（where to change）

| 需求 | 位置 |
|------|------|
| 對外 REST、租戶、計量 | `services/platform/` |
| 拒答門檻、引用集合 | `services/consult/` |
| 語料、檢索、推論 | `services/canon/` |
| 服務間介面 | `proto/`（先改契約，再改兩側） |

起點導覽見 [quickstart](../quickstart.md)。
