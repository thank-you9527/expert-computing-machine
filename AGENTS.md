# MONKEY MEME 工程規範

MONKEY MEME 是私人使用、手機優先的一頁式梗圖收藏工具。v0.1 包含貼上、選檔、拖曳、WebP 壓縮、重複檔案檢查、本機搜尋、預覽、複製、下載、原生分享、編輯、確認後刪除與收藏統計。

## 架構與範圍

- app.py 提供 FastAPI 轉接層。library.py 管理圖片處理、SQLite 搜尋與 Storage 介面。static/ 使用原生 HTML、CSS、JavaScript。
- SQLite 保存中繼資料，本機 Storage 保存 WebP 及縮圖。新增搜尋或儲存後端時保留現有資料與操作語意。
- v0.1.1 支援本機與 Google Drive 儲存、Drive 維護工具及 Cloudflare Access JWT 正式模式。兩種運行模式只綁定 localhost。AI、多人帳號及動畫不在目前範圍。

## 開發與驗證

- 修改前檢查 Git 狀態、README 及測試。保留既有變更。未經明確授權不提交、不推送、不部署。
- 用隔離的 pytest tmp_path 測試，禁止使用私人收藏。祕密、本機設定、圖片和 SQLite 檔案留在 Git 外。
- 保留 Host、Origin、大小及寫入請求檢查。正式模式所有路由驗證 Access JWT 簽章、issuer、audience 及期限，禁止共享快取。對外存取及 Tunnel 設定須取得使用者授權。
- Drive 使用 drive.file 與專屬私有資料夾。上傳先持久化預配 ID，重試沿用該 ID。未確認遠端刪除時保留索引。轉移與匯出保留本機已有圖檔，對帳報告差異。
- SQL 使用參數化。處理寫入失敗、重試與結果不明，僅在伺服器確認後顯示成功。時間使用 SystemClock 注入，儲存 UTC ISO 8601。
- 資料結構變更需可重複遷移及可還原。收尾執行 pytest，記錄瀏覽器驗證、限制及是否需要遷移。
