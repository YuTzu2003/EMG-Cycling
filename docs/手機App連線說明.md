# 手機 App 連線說明

這份文件說明 iPad／iPhone App 如何連到 EMG-Cycling 網站，讀取測試紀錄、分析結果，並送出影片分析。

手機 App 使用自己的**登入憑證**，和 Qt 收集程式用的**裝置 API 金鑰**是兩套分開的機制，互不影響。

---

## 1. 連線前準備

### 伺服器位址

```
http://<電腦的區網 IP>:50000/api/v1
```

- 目前這台電腦的 Wi‑Fi IP 是 `192.168.1.17`，所以位址是 `http://192.168.1.17:50000/api/v1`。
- 電腦換網路或重新取得 IP 後，位址會跟著變。建議在 App 的設定頁讓使用者自己輸入伺服器位址。
- 連接埠以專案 `.env` 的 `WEB_PORT` 為準，目前是 `50000`。

### 網路條件

- 手機和電腦要連**同一個 Wi‑Fi**。
- Windows 防火牆要允許 TCP 50000 埠的連入連線（目前已有「emg-cycling」規則）。
- 檢查方式：用手機的 Safari 打開 `http://192.168.1.17:50000/login`，看得到登入頁就代表連得通。

### 帳號

- 使用網站的帳號和密碼登入，帳號由管理員在網站的「使用者管理」頁建立。
- 同一個帳號可以在多台手機上同時登入，**每個帳號最多 5 台**。

---

## 2. iOS 專案設定（必要）

網站目前使用 `http`，而且位在區域網路內，iOS 預設會擋下這兩種連線。請在 `Info.plist` 加上：

```xml
<key>NSAppTransportSecurity</key>
<dict>
    <key>NSAllowsLocalNetworking</key>
    <true/>
</dict>
<key>NSLocalNetworkUsageDescription</key>
<string>連線到實驗室電腦讀取 EMG 分析結果</string>
```

| 設定 | 用途 |
|---|---|
| `NSAllowsLocalNetworking` | 允許 App 用 http 連區網位址。少了它，請求會直接失敗。 |
| `NSLocalNetworkUsageDescription` | 第一次連線時，iOS 會跳出「允許存取區域網路」的詢問，這段是顯示給使用者看的說明。使用者必須按「允許」。 |

> 若之後要從校外或外網連線，請先把網站改成 https，不要在 App 開放任意 http 連線。

---

## 3. 登入流程

### 3.1 登入取得憑證

```
POST /api/v1/auth/login
Content-Type: application/json
```

```json
{
  "username": "ipad",
  "password": "<密碼>",
  "device_name": "王醫師的 iPad"
}
```

| 欄位 | 必填 | 說明 |
|---|---|---|
| `username` | 是 | 網站帳號 |
| `password` | 是 | 網站密碼 |
| `device_name` | 否 | 顯示在網站「已登入的手機」清單上的名稱，沒給就顯示「未命名裝置」。建議用 iOS 的裝置名稱。 |

成功（200）：

```json
{
  "ok": true,
  "token": "<登入憑證>",
  "user": "ipad",
  "display_name": "iPad-user",
  "role": "user",
  "expires_in_days": 30
}
```

失敗：

| 狀態碼 | 意思 |
|---|---|
| 401 | 帳號或密碼不正確 |
| 429 | 同一個帳號從同一台裝置連續輸錯 5 次，鎖定 5 分鐘 |

**請把 `token` 存在 Keychain**，不要存在 UserDefaults 或一般檔案。

### 3.2 之後每個請求都帶上憑證

```
Authorization: Bearer <token>
```

### 3.3 App 啟動時

1. Keychain 裡沒有 token：進登入畫面。
2. 有 token：呼叫 `GET /api/v1/me`。
   - 回 200：直接進主畫面。
   - 回 401：刪除 token，進登入畫面。

### 3.4 登出

```
POST /api/v1/auth/logout
Authorization: Bearer <token>
```

回 `{"ok": true}` 後，刪除 Keychain 裡的 token。登出只會作廢這台手機的憑證，不影響其他手機，也不影響 Qt 收集程式。

### 3.5 憑證什麼時候會失效

收到 **401** 時，請一律刪除 token、回到登入畫面。可能的原因：

- 使用者在這台手機登出。
- 管理員在網站「使用者管理」頁把這台手機登出。
- 同帳號第 6 台手機登入，這台是最久沒用的，被自動登出。
- 閒置超過 30 天（每次使用都會重新計算 30 天）。

---

## 4. API 一覽

以下路徑都接在 `/api/v1` 後面，除了登入以外都要帶 `Authorization: Bearer <token>`。

| 用途 | 方法 | 路徑 |
|---|---|---|
| 登入 | POST | `/auth/login` |
| 登出 | POST | `/auth/logout` |
| 目前登入的帳號 | GET | `/me` |
| 測試紀錄列表 | GET | `/sessions` |
| 單筆測試分析結果 | GET | `/sessions/<session_id>` |
| 病人資料 | GET | `/patients/<patient_code>` |
| 影片分析狀態 | GET | `/sessions/<session_id>/analysis` |
| 送出影片分析 | POST | `/sessions/<session_id>/analysis` |
| 影片分析進度 | GET | `/sessions/<session_id>/analysis/jobs/<job_id>` |

所有回應都是 JSON，成功時 `ok` 為 `true`；失敗時 `ok` 為 `false`，`error` 是可以直接顯示給使用者的中文訊息。

### 4.1 `GET /me`

```json
{ "ok": true, "user": "ipad", "device": "王醫師的 iPad" }
```

### 4.2 `GET /sessions` 測試紀錄列表

查詢參數（都可省略）：

| 參數 | 說明 |
|---|---|
| `kind` | `formal`：只列正式騎乘；`baseline`：只列 20 秒基準測試 |
| `patient_code` | 只列某位病人；找不到病人時回 404 |
| `limit` | 最多回傳幾筆，預設 100，上限 500 |

回應：

```json
{
  "ok": true,
  "count": 17,
  "sessions": [
    {
      "session_id": "TEST-b788610b-...",
      "patient_code": "10002",
      "patient_name": "測試者B",
      "started_at": "2026-12-08T14:17:48",
      "status": "ready",
      "duration_seconds": 60,
      "duration_label": "1 分 00 秒",
      "test_item": "固定阻力騎乘",
      "is_baseline": false,
      "data_kinds": ["肌電", "踏板", "訓練器"],
      "has_video": true
    }
  ]
}
```

- 依建立時間排序，新的在前。
- `count` 是篩選後的總筆數，`sessions` 最多 `limit` 筆。
- `started_at` 是台北時間。

### 4.3 `GET /sessions/<session_id>` 單筆分析結果

查詢參數：`ftp_w`（功能性閾值功率，1–600，預設 200），用來計算 NP、IF、TSS。

回應結構：

```json
{
  "ok": true,
  "session": {
    "session_id": "...", "patient_code": "10002", "patient_name": "測試者B",
    "started_at": "2026-12-08T14:17:48", "test_item": "固定阻力騎乘",
    "is_baseline": false, "duration_seconds": 60, "duration_label": "1 分 00 秒"
  },
  "pedal": {
    "average_power_w": 53.1, "maximum_power_w": 120.0,
    "average_cadence_rpm": 50.1, "maximum_cadence_rpm": 70.0,
    "average_left_balance_percent": 49.5, "average_right_balance_percent": 50.5,
    "performance": {
      "normalized_power_w": 60.2, "intensity_factor": 0.3,
      "training_stress_score": 1.5, "ftp_w": 200
    },
    "power_series":   [{ "name": "功率", "data": [[0, 50.0], [1, 52.3]] }],
    "cadence_series": [{ "name": "踏頻", "data": [[0, 48.0], [1, 50.1]] }],
    "balance_series": [
      { "name": "左側", "data": [[0, 49.0]] },
      { "name": "右側", "data": [[0, 51.0]] }
    ]
  },
  "emg": {
    "unit": "mV",
    "muscles": [
      {
        "slot": 1, "name": "右股內側肌",
        "mean_rms_mv": 0.0167, "p95_rms_mv": 0.0445, "max_rms_mv": 0.0643,
        "baseline_rms_mv": 0.0254, "deviation_pct": -34.1, "level": "yellow"
      }
    ],
    "envelopes": [
      { "slot": 1, "label": "右股內側肌", "data": [[0.0, 0.012], [1.0, 0.018]] }
    ],
    "deviation_limits_pct": { "yellow": 20, "red": 40 }
  },
  "analysis": { "...": "同 4.5 影片分析狀態" },
  "web_url": "/analysis/sessions/<session_id>"
}
```

說明：

- 沒有踏板資料時，`pedal` 為 `null`；`performance` 也可能為 `null`。
- 曲線資料都是 `[秒, 數值]` 的陣列，每條最多 400 點（已降採樣，適合手機繪圖）。
- `emg.muscles[].level` 是和基準值比較的偏差等級（例如 `yellow`、`red`），門檻見 `deviation_limits_pct`。
- 20 秒基準測試（`is_baseline: true`）不做騎乘分析，`envelopes` 會是空陣列。
- 數值單位和網站頁面相同：RMS 為 mV、功率為 W、踏頻為 rpm。
- 欄位可能為 `null`（資料不足時），App 端請做好判斷。
- `web_url` 是網站上對應的分析頁路徑，需要時可接在伺服器位址後面用瀏覽器開啟（瀏覽器需另外登入網站）。

### 4.4 `GET /patients/<patient_code>` 病人資料

```json
{
  "ok": true,
  "patient": {
    "patient_code": "10002", "name": "測試者B", "gender": "男性",
    "notes": "", "height_cm": 172.0, "weight_kg": 65.0
  }
}
```

找不到病人時回 404。

### 4.5 `GET /sessions/<session_id>/analysis` 影片分析狀態

```json
{
  "ok": true,
  "videos": [
    { "slot": "video1", "label": "側面", "state": "ready", "name": "側面.mp4", "message": null },
    { "slot": "video2", "label": "正面", "state": "ready", "name": "正面.mp4", "message": null }
  ],
  "has_video": true,
  "analyzed": true,
  "analyzed_at": 1798561675.44,
  "cycle_count": 45,
  "can_start": true,
  "active_job": null
}
```

| 欄位 | 說明 |
|---|---|
| `videos[].state` | `processing`（轉檔中）、`ready`（可分析）、`error`（失敗，原因見 `message`） |
| `has_video` | 至少有一支影片可以分析 |
| `analyzed` | 是否已經有分析結果 |
| `analyzed_at` | 上次分析完成的時間（Unix 秒） |
| `cycle_count` | 影片偵測到的踩踏圈數 |
| `can_start` | 現在可以送出分析（有影片且沒有作業在跑） |
| `active_job` | 進行中的作業，格式同 4.7，沒有時為 `null` |

### 4.6 `POST /sessions/<session_id>/analysis` 送出影片分析

```json
{ "mode": "pose" }
```

| `mode` | 說明 |
|---|---|
| `pose`（預設） | 完整分析：骨架辨識、踩踏週期、逐圈 EMG、肌群報告 |
| `restore` | 只重新產生遺失的骨架影片 |

成功回 **202**：

```json
{ "ok": true, "job": { "id": "abc123", "kind": "videos", "state": "queued", "stage": "queued", "progress": 0, "error": null } }
```

失敗：

| 狀態碼 | 意思 |
|---|---|
| 404 | 找不到這筆測試 |
| 409 | 還沒上傳影片，或這筆測試已有分析作業在跑 |
| 429 | 分析佇列已滿，稍後再試 |
| 503 | 分析佇列暫時無法連線，稍後再送 |

### 4.7 `GET /sessions/<session_id>/analysis/jobs/<job_id>` 分析進度

```json
{ "ok": true, "job": { "id": "abc123", "kind": "videos", "state": "running", "stage": "pose", "progress": 42, "error": null } }
```

- `state` 依序為 `queued`（排隊中）→ `running`（執行中）→ `done`（完成）或 `error`（失敗，原因在 `error`）。
- `stage` 是目前步驟：`pose`（骨架辨識）、`render`（產生骨架影片）、`emg`（逐圈 EMG）、`muscle`（肌群報告）等。
- `progress` 是 0–100 的整數。
- 建議每 2–3 秒查一次，直到 `state` 變成 `done` 或 `error`。
- 回 404 代表找不到這次作業（例如伺服器重新啟動過），請改查 4.5 的分析狀態。

---

## 5. 錯誤處理總整理

| 狀態碼 | App 建議做法 |
|---|---|
| 401 | 刪除 token，回登入畫面 |
| 404 | 顯示 `error`（找不到測試、病人或作業） |
| 409 | 顯示 `error`（沒有影片或已有作業在跑） |
| 429 | 顯示 `error`，稍後再試（密碼錯太多次或分析佇列已滿） |
| 503 | 顯示 `error`，稍後再試 |
| 連線逾時 | 提示檢查 Wi‑Fi、伺服器位址，以及電腦上的網站是否有開 |

---

## 6. 管理員端

- **已登入的手機**：網站「使用者管理」頁，點選帳號後可看到「已登入的手機（台數 / 5）」清單，顯示裝置名稱和最後使用時間，每台都可以單獨登出。
- **手機遺失時**：到上面的清單把那台手機登出即可，其他手機和 Qt 收集程式都不受影響。
- **憑證有效天數**：可在 `.env` 設定 `MOBILE_SESSION_DAYS`（預設 30 天），修改後要重新啟動網站。
- **注意**：修改帳號密碼**不會**自動登出已登入的手機，需要的話請到清單逐台登出。

---

## 7. 快速測試（電腦上用 PowerShell）

登入：

```powershell
curl.exe -H "Content-Type: application/json" -d "{\"username\":\"ipad\",\"password\":\"<密碼>\",\"device_name\":\"test\"}" http://192.168.1.17:50000/api/v1/auth/login
```

用回傳的 token 讀測試紀錄：

```powershell
curl.exe -H "Authorization: Bearer <token>" http://192.168.1.17:50000/api/v1/sessions
```

登出：

```powershell
curl.exe -X POST -H "Authorization: Bearer <token>" http://192.168.1.17:50000/api/v1/auth/logout
```
