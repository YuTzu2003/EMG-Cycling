## EMG Cycling Monitor

復健騎乘測試桌面程式，整合 Delsys EMG、阻力計與踏板資料，提供即時收集、RMS 分析、踩踏角度分析、資料庫儲存與歷次比較。

程式分為專案根目錄的 `pipeline/`（收集與分析）及 `gui/`（PySide6 介面），不使用 `src/` 目錄；`main.py` 是桌面程式啟動入口。

`gui/main_window.py` 負責主視窗初始化；介面、圖表、資料庫、裝置、EMG、分析與收集流程分別放在 `gui/` 內對應的模組。共用對話框與介面工作執行緒位於 `gui/components.py`，身體圖元件與主題分別位於 `gui/body_map.py`、`gui/theme.py`。身體圖的路徑資料存於 `pipeline/emg/anatomy_svg.json`，由同目錄的 `anatomy_svg_data.py` 載入。

### 功能

- 即時收集 EMG、阻力計與踏板資料。
- 顯示肌肉 RMS、功率、踏頻與左右平衡。
- 匯入 CSV 進行踩踏角度與肌肉活化分析。
- 將本機測試原始檔上傳至網站，由伺服器寫入 PostgreSQL/TimescaleDB。
- 匯出 HTML 分析報表。

### 環境需求

- Windows 10 或 11
- Python 3.12
- Delsys Trigno SDK Server
- Bluetooth LE 阻力計或踏板（選用）
- [uv](https://docs.astral.sh/uv/)

### 安裝 Delsys Trigno SDK

本程式透過 Trigno SDK Server 接收 EMG。請從 Delsys 官方 [Trigno SDK 支援頁](https://delsys.com/support/trigno-sdk/) 下載並安裝 **Delsys SDK Server Installer**；安裝後啟動 Trigno Control Utility，確認 Base Station 與感測器已連線，再將 Server 位址填入程式的 EMG 設定。

### 啟動

```powershell
uv sync
uv run main.py
```

### 基本流程

1. 在「設定」填寫病人資料。
2. 需要上傳時，在「伺服器上傳」填入網站網址與裝置 token，並測試連線。
3. 設定 EMG Server，連線阻力計與踏板。
4. 到「收集資料」開始或結束測試。
5. 在「本次摘要」檢視肌肉、踏板與踩踏角度分析，或匯出 HTML 報表。

在「基準值與判定設定」可從資料庫選擇同一受測者的基準測試，也可保留原有的「匯入基準 CSV」流程。新儲存的基準測試會記錄取樣率、濾波設定與感測器 SID；舊資料若缺少這些資訊，載入前需由操作者明確確認與目前量測條件相同。

詳細操作請見 [系統使用說明](../docs/SYSTEM_USER_GUIDE.md)。
