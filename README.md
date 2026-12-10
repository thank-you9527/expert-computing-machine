# MONKEY MEME v0.1.1

猴猴企業級嘲諷素材管理中心。私人使用、手機優先的本機梗圖收藏網站。

## 在 Windows 啟動

在本 repository 根目錄用 PowerShell 執行。需要 Python 3.11 或更新版本。

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

開啟 [MONKEY MEME](http://127.0.0.1:8765/)。用 Ctrl+C 停止。預設資料在 repository 下的 data 目錄，包含 collection.sqlite3 和 images。可將 .env.example 複製為 .env，自訂 DATA_DIR。既有 MONKEY_MEME_DATA 仍可使用，DATA_DIR 優先。若改用其他路徑，建議放在 Git 工作目錄之外。備份時停止服務並複製整個資料目錄，還原時使用同一組 SQLite 與圖片檔。初次啟動會建立資料表，不需手動 migration。

## 使用方式

在頁面貼上圖片，或按「新增梗圖」後點「貼上圖片」、選檔或拖入上傳區。若剪貼簿權限不可用，可用檔案選擇器。輸入標題，可加逗號分隔的標籤及備註。接受 JPEG、PNG、靜態 GIF、WebP、BMP，上限 12 MiB、2,400 萬像素。應用程式校正 EXIF 方向後輸出不含 EXIF 的 WebP，保留透明背景，長邊最多 1280 px。遇到複雜圖片可能超過 200 KB，儲存後會提示。重複檢查比較原始檔案 SHA-256，重新編碼或截圖可能有不同雜湊。

空白分隔多關鍵字，每個詞都須在標題、標籤或備註命中。排序為完整標題、標題片段、標籤、備註，同順位新圖在前。多詞依各詞最佳命中欄位中順位最低者排序。首頁每批最多 24 張，統計顯示整個收藏的處理後圖片容量。點圖開啟大圖，可複製 PNG、下載 WebP，或在支援的瀏覽器使用檔案分享。

## 驗收

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

可另用 Chromium 跑端到端驗收，涵蓋模擬貼上與拖放、選檔、壓縮、重複檔案、搜尋、下載、編輯、重啟及刪除。Playwright 僅供選用的開發驗收。

```powershell
.\.venv\Scripts\python.exe -m pip install playwright
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe tools/verify_browser.py
```

自動測試使用臨時資料庫。實機手動驗收建議先使用獨立臨時資料目錄，例如在 PowerShell 設定
`$env:DATA_DIR = Join-Path ([IO.Path]::GetTempPath()) ("monkey-meme-" + [guid]::NewGuid())`，
再從同一視窗啟動服務。

1. 在 Windows 用截圖工具複製圖片，回到網頁按 Ctrl+V，確認開啟新增視窗並顯示預覽。另用選檔與拖曳各新增一張。
2. 在結果點「複製」，到支援圖片貼上的程式貼上，確認圖片與透明背景。若權限被拒絕，確認提示及下載仍可用。
3. 在支援原生檔案分享的手機瀏覽器，按「分享」開啟系統分享介面，驗證取消與下載替代。實體手機驗收需在手機自己的 loopback 執行服務，或使用另行授權且受認證及 HTTPS 保護的測試環境。
4. 用瀏覽器裝置模擬檢查雙欄、小螢幕按鈕、深色模式及放大預覽。實機另驗證 iOS Safari 與 Android Chrome 的相簿選檔、捲動及分享。

## 儲存與正式部署

預設為開發模式和本機儲存，固定監聽 127.0.0.1。Google Drive 模式採使用者 OAuth `drive.file`，以專屬資料夾保存 WebP，本機 SQLite 保存收藏與 File ID 對照，另保留本機縮圖。正式模式須設定公開 Host、Cloudflare Access issuer 與應用 AUD，所有回應皆在 JWT 驗證之後才提供私人資料。

Windows 移植、首次授權、轉移、備份、回退、Access／Tunnel 設定及 Android 實機驗收請見 [DEPLOYMENT.md](DEPLOYMENT.md)。雲端寫入結果不明時，可使用一致性檢查及同一原檔重試。Drive 刪除使用垃圾桶，服務確認後才移除索引。
