# 文件

- [canon 語料、檢索與投影](canon-corpus.md) - canon sync 匯入與歷史回推、字面加語意的混合檢索、分詞器藍綠切換、as_of、函釋與行政法院裁判附掛、精排降級。
- [canon 標註、驗證與推論](canon-reasoning.md) - 無人工審核的抽取與驗證閘門、只讓已確認陳述參與的 clingo 推論（Evaluate）、ExtractFacts 的不信任模型輸出，以及候選結論語意。
- [canon 知識服務](canon.md) - Python 知識服務：CanonService 與 ReasoningService、canon CLI、PostgreSQL 唯一真值、遷移不變式、ENVCITE_CANON_* 設定、資料庫角色與分層守門。
- [consult 接地服務](consult.md) - 租戶隔離的 Ground 管線：向 canon 檢索、由程式指派封閉引用代號、依規則判定可否作答；不執行生成模型。
- [platform 有依據回答、入口與 MCP](platform-answer.md) - platform 的可選回答管線與引用核驗、結論區塊、入口對話紀錄的隱私，以及包裝同一批閘道的 MCP 工具。
- [platform 控制平面與對外 REST](platform.md) - 多租戶控制平面：API key 認證、方案與模組、限流、計量、冪等接地端點，以及呼叫 canon 與 consult 的 gRPC 邊界。
