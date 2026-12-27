# 文件

- [gRPC 契約與 buf 相容性](grpc-contracts.md) - envcite.canon.v1 與 envcite.consult.v3 的服務邊界、metadata、LawIdentifier／as_of 語意、google.rpc.ErrorInfo、WIRE_JSON 相容規則與產生碼流程。
- [系統總覽與 Monorepo 邊界](overview.md) - 三個獨立部署的服務（platform、consult、canon）、單一 buf module、共用 libs、兩份資料庫，以及依路徑分流的 CI。
