# 貢獻指南

繁體中文 | [English](CONTRIBUTION.en.md)

架構與依賴邊界見 [ARCHITECTURE.md](ARCHITECTURE.md)；
常用指令見 [Makefile](Makefile) 或 `make help`。
修改前先讀相關程式與測試。

## 環境設定

使用 Python 3.11 與 `uv`：

```bash
make setup
cp .env.example .env
```

依 [`.env.example`](.env.example) 填入所需設定：

- Agent 需要 `GOOGLE_API_KEY`。
- 社員與活動資料需要 `NTUAI_MCP_URL`、`NTUAI_MCP_API_KEY` 及相應讀寫權限。
- `MCP_SERVER_URL` 是 Agent 連接**本地 Ian tools** 的位址，
  預設 `http://localhost:5191/mcp`，不是遠端 `NTUAI_MCP_URL`。
- Agent 與 Ian MCP 必須設定相同且獨立的 `MCP_AUTH_SECRET`，
  可用 `openssl rand -hex 32` 產生；未設定或少於 32 bytes 會明確失敗。
  不可重用 `NTUAI_MCP_API_KEY`，跨主機連線使用 HTTPS。
  呼叫者身分已移出工具參數，Agent 與 MCP 必須一起部署更新。
- Discord、Facebook、LINE 與 ngrok 依要啟動的平台設定即可。

鎖定的 `discord` 套件（2.3.2）提供 `discord.py`（2.7.1），其
`discord/player.py` 會匯入 `audioop`，因此在 Python 3.11 產生棄用警告。
上游 `discord.py` 對 Python 3.13 以上宣告 `audioop-lts` 相依，
以便在標準函式庫移除 `audioop` 後仍可匯入；但不會消除 Python 3.11 的警告。
詳見[上游議題](https://github.com/Rapptz/discord.py/issues/9477)。
驗證目標執行環境前，不要提高 Python 版本上限；升版時須檢查 Discord 啟動與測試。

不要提交 `.env`、憑證或真實使用者資料。

## 本地聊天

不必啟動 Discord 或 Webhook。分別在兩個終端機執行：

```bash
uv run ian mcp --host 127.0.0.1 --port 5191
```

```bash
uv run ian chat
# 或使用社員測試身分
uv run ian chat --identity member --timeout 120
```

FAQ 需要 RAG 初始化成功；活動查詢需要 Events 讀取權限。
若更換 MCP port，需同步設定 `MCP_SERVER_URL`。

CLI 使用 Discord 平台的專用測試識別碼，不連接 Discord：

| 身分 | `discord_acc_id` | 必要資料 |
|------|------------------|----------|
| `visitor`（預設） | `ian-test-visitor` | 不得綁定 User |
| `member` | `ian-test-member` | 有效會籍，且非幹部 |
| `staff` | `ian-test-staff` | 已綁定，role 含 `admin` 或 `check-in-staff` |

角色與偏好每次提問前從資料來源載入；查詢失敗或身分不符會報錯。
請勿以其他人的帳號取代測試識別碼。

- `/identity visitor|member|staff`：切換身分並清除對話。
- `/clear`：清除對話，不重設每日額度。
- `/exit`、Ctrl+D 或 Ctrl+C：退出並清理 Agent。
- `--timeout`：單次查詢或 Agent 呼叫逾時秒數；逾時會結束 CLI。

**這不是 sandbox 或 dry run。** 綁定、訂閱、偏好與通知都會真的執行；
模型也可能自行呼叫幹部通知工具，`subscribe=null` 不會阻止這類通知。
寫入與通知請在測試環境驗證，正式環境僅做唯讀測試。
CLI 不寫入正式聊天紀錄，Agent 日誌只輸出本地；這不代表工具副作用已隔離。

## 啟動服務

```bash
uv run ian --help
uv run ian serve              # MCP、Webhook、Reminder、Discord
```

也可分別執行 `ian mcp`、`ian webhook`、`ian reminder --daemon` 或 `ian discord`
（均透過 `uv run`）。Discord 按一次 Ctrl+C 即可關閉並清理 Agent。

Docker Compose 使用 CPU 映像，包含 ngrok：

```bash
make docker-build
make docker-up
make docker-logs
make docker-down
```

服務健康與 readiness 的差異見[架構文件](ARCHITECTURE.md#執行與觀測)。
需要 metrics backend 時，依 [`.env.example`](.env.example) 啟用 OTLP，
並以 `docker compose --profile observability up -d` 啟動 Collector、Prometheus 與 Grafana。

## 修改與驗證

- 維持[依賴方向](ARCHITECTURE.md#程式分層)，沿用既有命名、helpers 與測試風格。
- 只修改任務相關內容，不覆蓋或還原他人的未提交變更。
- 行為修改需補對應測試；外部 MCP、LLM 與平台 API 優先使用 mock。
- 相同流程、不同輸入優先使用參數化測試；合併案例時保留行為斷言，並以
  `uv run pytest --cov-branch` 比對修改前後的行與分支覆蓋率。
- 設定變更同步更新 [`.env.example`](.env.example)；操作方式變更同步更新相關文件。
- 日誌、fixtures、文件與 PR 不得含憑證、個資或真實平台帳號 ID。

提交前執行：

```bash
make test
make precommit
```

平台、Docker、RAG 或啟動流程變更需另附對應驗證步驟。
Agent 生成完成不代表訊息已送達，配送問題需查 gateway 日誌。

## 提交 PR

1. 從最新 `main` 建立分支，建議使用 `fix/`、`feat/`、`docs/` 等前綴。
2. Bug 與功能需求先用 [issue template](.github/ISSUE_TEMPLATE/) 開 issue。
3. 使用 [PR template](.github/PULL_REQUEST_TEMPLATE.md)，連結 issue，
   列出影響範圍、實際執行的驗證與結果；未執行的檢查需註明原因及風險。
4. PR title 沿用 issue 前綴，例如 `[Bug]: ...`、`[Feature]: ...`、`[Docs]: ...`。
