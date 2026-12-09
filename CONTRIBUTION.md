# CONTRIBUTION.md

繁體中文 | [English](CONTRIBUTION.en.md)

這份文件給本專案的貢獻者參考。開始修改前，請先讀相關檔案，而不是只依賴這份摘要。

## 先讀這些

- [`ARCHITECTURE.md`](ARCHITECTURE.md)：系統架構與核心元件說明。
- [`Makefile`](Makefile)：常用開發、測試、pre-commit、Docker 指令。
- [`.github/ISSUE_TEMPLATE/`](.github/ISSUE_TEMPLATE/)：bug / feature issue 格式。
- [`.github/PULL_REQUEST_TEMPLATE.md`](.github/PULL_REQUEST_TEMPLATE.md)：PR 必填內容與影響檢查。
- 相關程式碼與測試：改哪個模組，就先讀該模組與對應 tests。

## 專案分層

- `src/ian/domain/`：無 I/O 的 models 與純規則。
- `src/ian/application/`：use cases、DTO 與 application-owned Protocols。
- `src/ian/infrastructure/`：Payload MCP、notification、LangGraph 與 Hybrid RAG concrete adapters/runtime。
- `src/ian/gateways/`：Discord、FB/LINE webhook 與 FastMCP inbound adapters。
- `src/ian/entrypoints/`：Reminder scheduler 與 process supervisor；只負責 process lifecycle。
- `src/ian/bootstrap.py`：唯一 dependency composition root。
- `tests/`：pytest 測試，依 domain、application、adapter/gateway 與整體架構規則分類。

修改時請維持依賴方向：`gateways/entrypoints -> application -> domain`，`infrastructure` 實作 application ports，並只由 `bootstrap.py` 組裝。Application 不可 import infrastructure、gateway、entrypoint、HTTP/MCP 或平台 SDK。

## 初始化環境

本專案使用 Python 3.11 與 `uv` 管理依賴。首次設定：

```bash
make setup
```

常用指令請看 `make help`。

## 環境變數

需要本機服務或串接平台時，先建立 `.env`：

```bash
cp .env.example .env
```

再依需求填入實際值。主要變數包含：

| 變數 | 說明 |
|------|------|
| `DISCORD_BOT_TOKEN` | Discord Bot Token |
| `DISCORD_LOG_CHANNEL_ID` | Discord 日誌頻道 ID |
| `STAFF_NOTIFICATION_CHANNEL_ID` | 幹部通知頻道 ID |
| `GOOGLE_API_KEY` | Google Gemini API Key |
| `PAGE_ACCESS_TOKEN` | Facebook Page Access Token |
| `FB_VERIFY_TOKEN` | Facebook Webhook 驗證 Token |
| `NTUAI_MCP_URL` | ntuai.dev Payload MCP endpoint |
| `NTUAI_MCP_API_KEY` | Events、Users 與 Memberships MCP API Key |
| `NTUAI_MCP_TIMEOUT_SECONDS` | Payload MCP 呼叫逾時秒數 |
| `MCP_SERVER_URL` | Agent 連接 Ian MCP tools 的位址，預設 `http://localhost:5191/mcp`，不是 ntuai.dev 資料來源 |
| `LINE_CHANNEL_ACCESS_TOKEN` | LINE Channel Access Token |
| `LINE_CHANNEL_SECRET` | LINE Channel Secret |
| `LINE_ALLOWED_GROUPS` | LINE 白名單群組 ID（逗號分隔） |
| `NGROK_AUTHTOKEN` | ngrok Auth Token |

不要提交 `.env`、API key、token、private key、個資或真實使用者資料。

## 本地開發

查看現有 CLI 指令：

```bash
uv run ian --help
```

常見服務可分別啟動：

```bash
uv run ian serve
uv run ian mcp --port 5191
uv run ian webhook
uv run ian reminder --daemon
uv run ian discord
```

### 本地聊天與測試身分

不必啟動 Discord、Webhook 或 reminder。先在一個終端機啟動 Ian MCP：

```bash
uv run ian mcp --host 127.0.0.1 --port 5191
```

在另一個終端機啟動互動 CLI：

```bash
uv run ian chat
uv run ian chat --identity member --timeout 120
```

需要 `GOOGLE_API_KEY`，以及可查詢 Users／Memberships 的 `NTUAI_MCP_URL`、
`NTUAI_MCP_API_KEY`。FAQ 需要 MCP 的 RAG 初始化成功；活動查詢另需 Events 讀取權限。
若 Ian MCP 使用不同 port，在 `.env` 設定 `MCP_SERVER_URL`；它與遠端資料來源
`NTUAI_MCP_URL` 是不同設定。

CLI 固定使用 Discord 平台查詢以下**專用測試識別碼**，不需要連接 Discord：

| 身分 | `discord_acc_id` | 必要資料 |
|------|------------------|----------|
| `visitor`（預設） | `ian-test-visitor` | 不得綁定任何 User |
| `member` | `ian-test-member` | 已綁定 User，有有效 Membership，且不是幹部 |
| `staff` | `ian-test-staff` | 已綁定 User，role 包含 `check-in-staff` 或 `admin`；會籍非必要 |

這些是合成的測試識別碼，不要替換成其他人的帳號。角色、tier 與偏好均由資料來源查詢，
每次提問前重新載入；查詢失敗或身分不符會明確報錯，不會降級成訪客。

- `/identity visitor|member|staff`：切換身分並清除舊對話；錯誤的身分不會切換。
- `/clear`：清除當前記憶；不會重設每日使用額度，切換回原身分也不會重設。
- `/exit`、Ctrl+D 或 Ctrl+C：結束聊天並清理 Agent dispatcher。
- `--timeout`：單次身分查詢或 Agent 呼叫的逾時秒數；逾時會結束 CLI。

Agent 日誌只輸出本地，不傳送 Discord startup／對話日誌；CLI 不寫入正式聊天紀錄。
**這不是 sandbox 或 dry run**：MCP 工具仍使用設定的真實資料來源與通知 adapter。
修改綁定、訂閱、偏好及發送通知都會真的執行；即使測試帳號的 `subscribe=null`，
幹部通知仍可能發送給真實社員。請在測試環境驗證寫入／通知；正式環境僅做唯讀測試。

手動 smoke test：以訪客詢問 FAQ，切換 `member` 詢問會籍相關問題，再切換 `staff`
確認身分可載入（正式環境不要呼叫通知工具），最後使用 `/clear`、`/exit`。
模型產生回答不代表通知已安全隔離，也不取代各平台配送測試。

本專案使用 pre-commit 執行輕量的格式、lint 與 repository hygiene 檢查。首次環境設定已包含 hook 安裝；若需要手動執行所有檔案檢查：

```bash
make precommit
```

FAISS 依賴在 `pyproject.toml` 以平台 marker 明確指定：macOS 安裝 `faiss-cpu`，Linux x86_64 / CUDA 容器安裝 `faiss-gpu-cu12`。

## Docker Compose

Docker Compose 啟動需要 NVIDIA GPU 及 [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html)。

```bash
make docker-build
make docker-up
make docker-logs
make docker-down
```

容器透過 `ian serve` 依序啟動服務：

1. 啟動 MCP Server（port 5191），等待 health check 通過（模型載入約需 60-90 秒）。
2. 啟動 Flask Webhook Server（port 5190）。
3. 啟動 Daily Event Reminder Daemon（每日 19:00 UTC+8 自動通知）。
4. 啟動 Discord Bot。

## 貢獻流程

開始貢獻前，請先從最新主分支建立新 branch：

```bash
git switch main
git pull
git switch -c <type>/<short-description>
```

Branch 建議使用 `fix/`、`feat/`、`docs/`、`refactor/`、`test/` 或 `chore/` 前綴。

若是 bug 或功能需求，請先開 issue，並使用 [`.github/ISSUE_TEMPLATE/`](.github/ISSUE_TEMPLATE/) 內的 template。送出 PR 時，請使用 [`.github/PULL_REQUEST_TEMPLATE.md`](.github/PULL_REQUEST_TEMPLATE.md)，連結相關 issue，並清楚寫出測試方式與影響範圍。

PR title 請比照 issue title 前綴，例如：

- `[Bug]: fix Discord webhook retry handling`
- `[Feature]: add member subscription settings`
- `[Docs]: update local development guide`
- `[Refactor]: simplify reminder scheduling`
- `[Test]: cover URL validation edge cases`
- `[Chore]: update dependency lockfile`

## 開發注意事項

- 優先新增或更新測試，特別是 `domain` 純邏輯、權限判斷、URL 驗證、prompt injection、member role 與 notification 行為。
- 修改 Discord、Webhook、MCP、Reminder 或 Docker 行為時，請在 PR 的 Impact Checklist 寫明驗證方式。
- 新增或變更環境變數時，必須同步更新 `.env.example` 與本文件。
- 不要在 logs、測試 fixture、文件或 PR 中暴露 token、API key、private key、個資、社員資料或平台帳號 ID。
- 對外部 API、Google Sheets、Discord、LINE、Facebook 的測試應避免依賴真實服務；能 mock 就 mock。
- RAG、FAISS、模型載入與平台 webhook 相關改動可能受環境影響，請補上可重現的本地或 Docker 驗證步驟。
- 保持 commit 與 PR 範圍聚焦，避免混入不相關格式化或重構。
- 如果遇到既有未提交變更，先確認來源；不要覆蓋或 revert 別人的修改。

## 驗證

提交 PR 前至少確認測試與 pre-commit：

```bash
make test
make precommit
```

若改到 Docker、啟動流程或平台整合，請依 `Makefile` 與本文件額外驗證對應服務。若未能執行某些檢查，請在 PR 的 Testing 區塊說明原因與風險。

## 協作準則

- 先讀相關檔案與測試，再修改。
- 優先沿用既有架構、命名、測試風格。
- 只改與任務相關的檔案。
- 完成後回報實際變更與執行過的驗證指令。
