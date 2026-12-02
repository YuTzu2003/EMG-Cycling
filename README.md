# EMG Cycling

Flask 網頁系統，使用 PostgreSQL 17 與 TimescaleDB 儲存病人、騎乘紀錄及量測資料。桌面收集程式位於 `Qt-Desktop/`。

## 專案結構

| 路徑 | 用途 |
| --- | --- |
| `app.py` | 網站啟動入口 |
| `manage.py` | 帳號、裝置 token 與手動 EMG 匯入命令 |
| `modules/blueprints/` | 網頁頁面與 API |
| `modules/services/` | 資料庫、驗證及量測處理 |
| `static/` | 網頁 CSS 與 JavaScript |
| `docs/database.sql` | 資料表、索引及 TimescaleDB 設定 |
| `docs/create-database.sql` | 建立 `emg_cycling` 資料庫 |
| `docker-compose.yml` | PostgreSQL 與 pgAdmin 容器 |
| `docker-compose.init.yml` | 首次啟動時自動建立 `emg_cycling` 及資料表的容器設定 |
| `tests/` | 手動系統測試及測試資料產生器 |

## 首次部署

1. 執行 `docker compose up -d`。
2. 在 pgAdmin 的 `postgres` 資料庫執行 `docs/create-database.sql`。如已建立 `emg_cycling`，略過此步。
3. 在 `emg_cycling` 資料庫執行 `docs/database.sql`。
4. 複製 `.env.example` 為 `.env`，填入 PostgreSQL 密碼及網站密鑰。`PG_NAME` 應為 `emg_cycling`。
5. 執行 `uv sync`，再執行 `uv run app.py`，開啟 `http://127.0.0.1:5000`。

若要省略步驟 2、3，先複製 `.env.example` 為 `.env` 並設定 `PG_PASSWORD`，再執行 `docker compose -f docker-compose.init.yml up -d`。這份設定使用獨立資料卷，首次啟動會自動執行 `docs/database.sql`；若原本的容器正在使用 5432 或 5050 連接埠，請先執行 `docker compose -f docker-compose.yml down`。Docker 只會在資料卷為空時執行初始化 SQL，重新啟動不會重建或清除資料。

使用者表為空時，網站啟動會建立 `.env` 中 `BOOTSTRAP_ADMIN_*` 指定的管理員。預設帳號 `Admin`，預設密碼 `Admin123@@@`；上線前請修改密碼與密鑰。之後可在網頁使用者管理頁管理帳號。

管理命令範例：`uv run manage.py create-token --username Admin`；手動匯入範例：`uv run manage.py ingest-emg --csv sample.csv --patient P-001`。

資料流程見 [DATA_PIPELINE.md](docs/DATA_PIPELINE.md)，攝影機設定見 [GOPRO_SETUP.md](docs/GOPRO_SETUP.md)。
