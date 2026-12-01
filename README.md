## EMG 復健測試系統

本專案包含兩個程式：Flask 網站用於病人管理、測試資料查詢與分析，並連線 PostgreSQL/TimescaleDB；`Qt-Desktop` 桌面程式用於裝置設定、即時查看與收集 EMG、踏板及訓練器資料，將本機原始檔透過 API 上傳至網站。


### 執行需求

- Windows 與 Python 3.12 以上。
- [uv](https://docs.astral.sh/uv/)。
- 可連線的 PostgreSQL 17 + TimescaleDB。先依 [`docs/optimization/guides/14-migration-and-usage.md`](docs/optimization/guides/14-migration-and-usage.md) 建立資料庫與套用 schema。

新建資料庫的完整 DDL 見 [`docs/optimization/schema/01-schema.sql`](docs/optimization/schema/01-schema.sql)；舊版 PostgreSQL 資料庫的遷移腳本見 [`02-migrate-existing.sql`](docs/optimization/schema/02-migrate-existing.sql)。

### 設定資料庫

在專案根目錄執行：
```powershell
Copy-Item .env.example .env
```

編輯 `.env`，填入自己的連線資訊與密碼。
```dotenv
PG_HOST=127.0.0.1
PG_PORT=5432
PG_NAME=emg_cycling
PG_USER=postgres
PG_PASSWORD=請填入 PostgreSQL 密碼
WEB_SECRET_KEY=請填入一組隨機長字串
WEB_BEHIND_HTTPS_PROXY=0
BOOTSTRAP_ADMIN_USERNAME=Admin
BOOTSTRAP_ADMIN_PASSWORD=Admin123@@@
BOOTSTRAP_ADMIN_DISPLAY_NAME=系統管理員
```

第一次啟動網站時，若 `app_user` 資料表沒有任何使用者，系統會使用這三個
`BOOTSTRAP_ADMIN_*` 設定建立一位 `admin`。成功建立後可從網站的「使用者管理」新增一般使用者。

### 啟動網站
在專案根目錄執行：
```powershell
uv sync
uv run app.py
```

本機開啟 `http://127.0.0.1:5000`。網站可建立病人、選擇資料庫測試、查看肌電與踏板分析、比較測試，以及匯入 CSV。踩踏角度分析需要同一次測試的原始 EMG 與踏板角度或曲柄事件資料；缺少資料時，頁面會顯示各分析項目的預留位置與提示。

### 啟動 Qt 收集程式
在另一個 PowerShell 視窗執行：
```powershell
cd Qt-Desktop
uv sync
uv run main.py
```

網站使用根目錄的 `.env` 連線 PostgreSQL/TimescaleDB。Qt 收集端先把資料保存在本機，再透過 API 上傳；不上傳時，本機檔案仍會保留。Qt 的詳細操作請參閱 [Qt-Desktop/README.md](Qt-Desktop/README.md)。

### 網頁程式分類

`modules/blueprints/` 依功能分為 `patient/views.py`（病人管理）、
`analysis/views.py`（分析與報表）、`auth/views.py`（登入）、
`api/endpoints.py`（Qt 上傳 API）及 `raw_download/views.py`（原始檔下載）。
資料庫連線、入庫、身分驗證與 session 讀寫則位於 `modules/services/`。
資料庫重構與系統測試結果見 [系統測試紀錄](docs/SYSTEM_TEST_2026-12-02.md)。
