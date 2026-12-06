## 復健騎乘肌電收集 (EMG Cycling Collector)

復健騎乘測試桌面程式，整合 Delsys EMG、藍牙阻力計、踏板與最多兩台 GoPro 攝影機。測試資料先儲存在本機，再透過網站 API 上傳；程式不直接連線 PostgreSQL。


### 功能

- 即時收集 Delsys EMG、藍牙阻力計與踏板資料，顯示肌肉 RMS、速度、功率、踏頻及左右平衡。
- 掃描藍牙裝置並指定阻力計、踏板與攝影機；可設定兩台 GoPro，於收集時同步控制錄影。
- 從攝影機下載最新影片或選擇影片，儲存至收集資料夾。
- 收集前選擇受測者、測試項目與輸出資料夾；原始 CSV 會先保存在本機。
- 以網站網址和裝置 token 測試連線，並將原始 CSV 與基準資料上傳至網站。若上傳失敗，原始檔仍保留在本機，可稍後重試。
- 測量 20 秒 EMG 基準，從網站載入受測者既有基準，並在即時畫面查看肌肉 RMS 與基準比較。
- 匯入 EMG、踏板與校正角度 CSV，查看 RMS、Peak、包絡線、踏板摘要、踩踏角度及前後段變化。
- 比較同一受測者的歷次 RMS，並匯出 HTML 分析報表與角度分析資料。

### 環境需求

- Windows 10 或 11
- Python 3.12
- Delsys Trigno SDK Server
- Bluetooth LE 阻力計或踏板（選用）
- [uv](https://docs.astral.sh/uv/)

### 安裝 Delsys Trigno SDK

本程式透過 Trigno SDK Server 接收 EMG。請從 Delsys 官方 [Trigno SDK 支援頁](https://delsys.com/support/trigno-sdk/) 下載並安裝 **Delsys SDK Server Installer**；安裝後啟動 Trigno Control Utility，確認 Base Station 與感測器已連線，再將 Server 位址填入程式的 EMG 設定。

### 啟動

在 `Qt-Desktop` 目錄或使用 EMG Cycling Collector.exe(單機版)執行：

```powershell
uv sync
uv run main.py
```

### 基本操作

1. 在「設定」頁測試網站連線，選取受測者；首次使用時填入網站網址與管理者提供的裝置 token。
2. 掃描並指定 EMG、阻力計、踏板與攝影機裝置；需要雙攝影機時，分別設定攝影機 1 與攝影機 2。
3. 前往「收集資料」，在測試項目旁選擇輸出資料夾，設定收集時間後開始收集。
4. 完成後按「儲存並上傳」將本機原始 CSV 傳到網站；若暫不需要上傳，可捨棄本次測試。
5. 在「後續分析」查看本次肌電、踏板與踩踏角度結果；在「測試比較」比較歷次資料。