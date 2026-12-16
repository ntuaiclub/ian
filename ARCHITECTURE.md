# Architecture

Ian 是支援 Discord、Facebook Messenger 與 LINE 的社團 AI Agent。
開發與啟動方式見 [CONTRIBUTION.md](CONTRIBUTION.md)。

## 系統流程

```text
Discord / Facebook / LINE / Local chat
                  |
              AgentService
                  |
          LangGraph + Gemini
                  |
       Ian MCP tools (Streamable HTTP)
          /          |           \
    ntuai.dev    Hybrid RAG     通知 adapters
    Payload MCP  BM25 + FAISS   Discord / FB / LINE
```

Discord、Facebook 與 LINE gateway 查詢會員與平台顯示名稱後，共用
`AgentService.handle_message()` 決定角色、建立 `AgentRequest` 並檢查回覆不能為空。
本地聊天保留直接呼叫 `handle(AgentRequest)` 的方式與測試身分驗證。
Gateway 保留事件過濾、會員查詢失敗策略、loading／typing、配送與配送後的聊天紀錄；
gateway metrics 也由平台在配送完成後結算，不以 Agent 生成成功視為配送成功。
Discord 會員查詢失敗會降級繼續；LINE／Facebook 則中止當次處理。
LINE 不配送使用上限提示；Discord FAQ 不寫入聊天紀錄。
Agent 管理對話記憶、用量與工具呼叫，透過 Ian MCP 搜尋資料或執行操作。
每日提醒則由 scheduler 直接呼叫 application services，不經 LLM。

## 程式分層

| 位置 | 職責 |
|------|------|
| [`domain/`](src/ian/domain/) | 無 I/O 的 models 與純規則 |
| [`application/`](src/ian/application/) | Use cases、DTO 與 outbound Protocols |
| [`infrastructure/`](src/ian/infrastructure/) | Payload MCP、通知、聊天紀錄、Agent 與 RAG 實作 |
| [`gateways/`](src/ian/gateways/) | Discord、Webhook、FastMCP 與本地聊天入口 |
| [`entrypoints/`](src/ian/entrypoints/) | Reminder scheduler 與多程序 supervisor |
| [`bootstrap.py`](src/ian/bootstrap.py) | 唯一的 dependency composition root |
| [`config.py`](src/ian/config.py) | 環境變數與路徑設定 |
| [`cli.py`](src/ian/cli.py) | Typer CLI |

依賴方向為 `gateways/entrypoints -> application -> domain`；
infrastructure 實作 application 定義的 ports，由 bootstrap 組裝。
Application 不依賴 infrastructure、gateway 或外部 SDK。
組裝本身不執行網路 I/O、載入模型、啟動執行緒或發送通知。

## 資料與權限

- **MCP 呼叫者**：Gateway 的平台帳號經 runtime queue 傳遞，在消費端建立
  request-scoped 身分；HTTP client 每次請求附上 60 秒有效的 HS256 JWT。
  Ian MCP 驗證簽章、issuer、audience、有效期與身分格式後才建立呼叫者 context。
  工具不接受模型指定 `platform`、`account_id` 或通知發起者姓名。
  無呼叫者的已簽署服務憑證只供初始化與工具探索，不能執行任何工具；
  `/health` 與 `/ready` 維持免驗證。角色與 tier 仍由資料庫判斷。
  Agent 與 MCP 共用獨立的 `MCP_AUTH_SECRET`；憑證不放入 prompt 或日誌，
  Account ID 不再放入 system message。
  這是內部服務驗證，不是完整 OAuth；持有共享密鑰的程序仍可冒名，
  被竊的 bearer token 在過期前仍可重放。若需隔離 Agent 遭入侵的風險，
  應另設可信身分簽發服務；上游服務 API key 不能取代逐操作授權。
- **社員與活動**：ntuai.dev Payload MCP 的 Users、Memberships、Events 是唯一來源。
  Repository 負責欄位 allowlist 與 schema 驗證，application 負責業務規則。
- **身分綁定**：以已驗證 Email 與有效會籍綁定平台帳號；更新後讀回確認。
- **活動權限**：依有效 Membership tier 與 Event `minimumTier` 判斷，
  不採信使用者自述或模型推測的角色。
- **通知**：`notify_staff` 發至指定 Discord 幹部頻道；`notify_members` 限已綁定的
  `admin`／`check-in-staff` 使用者，依收件者的單一 `subscribe` 平台發送。
  `subscribe=null` 表示取消訂閱。
- **每日提醒**：每日 19:00（UTC+8）檢查隔天活動，依 tier 與訂閱平台通知。
- **FAQ**：本地 [`data/`](data/) 經 BM25 與 FAISS 混合檢索，向量索引快取於
  [`cache/`](cache/)。
- **報名與簽到**：引導至 <https://ntuai.dev/events>，不由 Ian 代辦。

## 執行與觀測

`ian serve` 以獨立 process 執行 MCP、Webhook、Reminder 與 Discord。
Supervisor 等待 MCP liveness 後啟動其他服務，不等待外部依賴就緒。

| 端點 | 用途 |
|------|------|
| MCP `:5191/health` | Process liveness，不探測外部依賴 |
| MCP `:5191/ready` | Payload MCP capability、RAG 與平台設定；必要依賴未就緒回 `503` |
| Webhook `:5190/status` | Liveness 與平台設定摘要 |

Docker healthcheck 使用 `/health`；`/ready` 每次會連線外部 MCP，僅供手動診斷，
不應定時輪詢。平台設定缺漏會標為 degraded，但不單獨使 MCP readiness 回 `503`。
MCP port 不映射至 host，避免暴露可寫入資料的 tools。

- **聊天紀錄**：平台成功送出的文字問答以 append-only JSONL 保存；
  舊版 JSON array 不自動轉換，本地聊天不寫入正式紀錄。
- **日誌**：每次 Agent 請求僅向 Discord log channel 發送一則摘要，
  不含問題、回覆原文或工具參數／結果；逐步事件留在本地。
  Agent 完成不代表平台配送成功，需另查 gateway 日誌。
  Gateway 的 request correlation ID 透過 `AgentRequest`、runtime queue 與
  MCP `X-Correlation-ID` header 接續；同一 session 的不同請求使用不同 ID。
  Agent 重試耗盡以明確例外傳遞，保留友善回覆但計為 error；
  Facebook 依實際配送結果計數，失敗不寫入已送出的聊天紀錄。
  社員 tier 查詢故障仍以非社員權限處理，另發出 degraded 日誌與 member metric。
- **Metrics**：由 application-owned facade 定義，透過 OpenTelemetry 輸出；
  使用固定低基數 dimensions，不含個資、訊息或憑證。
  預設不啟用 exporter，可選 OTLP 與 Compose observability stack。

本地聊天共用真實 tools，**不是 sandbox**；即使 Agent 日誌只輸出本地，
工具仍可寫入資料或發送通知。測試限制見[本地聊天](CONTRIBUTION.md#本地聊天)。
