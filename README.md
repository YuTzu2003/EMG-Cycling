# EMG Cycling

本系統供醫師、物理治療師及復健團隊為病人進行復健騎乘測試，協助記錄測試期間的肌電與騎乘表現。團隊可檢視肌肉活化、踏板功率與左右平衡、踩踏角度變化，並透過基準測量和歷次紀錄追蹤個別病人的變化，作為復健評估參考。系統由 Qt 桌面收集程式與 Flask 網站組成，支援以下流程：

- **桌面收集**：收集 Delsys EMG、阻力計與踏板資料，可同步控制兩台攝影機，也能測量 20 秒肌電基準。原始測試檔先保存在本機，再上傳至網站。
- **網站管理與分析**：管理受測者、帳號和測試紀錄；查看肌電 RMS、踏板及踩踏角度分析，比較歷次測試，並下載原始資料與影片。
- **資料儲存**：網站使用 PostgreSQL／TimescaleDB 保存測試資料。

## 快速啟動（Windows）

需要 Docker Desktop、uv 與 Python 3.12；首次使用時：

1. 複製 `.env.example` 為 `.env`，設定資料庫密碼、網站金鑰及管理員帳密。
2. 啟動資料庫並安裝網站套件：

   ```powershell
   docker compose --project-directory . --env-file .env -f docs/docker-compose.yml up -d
   uv sync
   ```

3. 執行 `uv run app.py` 或雙擊 `start-website.bat`，會同時啟動網站與分析 worker。瀏覽器網址為 `http://127.0.0.1:5000`；已有 worker 時會共用，worker 意外結束時會自動重啟。按 `Ctrl+C` 關閉網站時，也會停止這次自動啟動的 worker。分析紀錄保存在 `logs/worker.log`。
4. 要長期架設時，改為執行以下指令：網站在背景執行、不顯示終端機，開機登入後自動啟動。

   ```powershell
   powershell -ExecutionPolicy Bypass -File deploy\website.ps1 start
   ```

詳細步驟與停止方式見 [網站架設說明](docs/系統部屬說明.md)。
