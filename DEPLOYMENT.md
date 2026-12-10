# MONKEY MEME v0.1.1 Windows 部署與交接

此文件供 OpenClaw 在經授權的 Windows 部署電腦上操作。向使用者取得實際子網域、Google OAuth Desktop 憑證、Google 登入同意、Cloudflare Access team URL、Application Audience、允許登入的身分及使用的 Tunnel。把設定值保留在部署機的私有設定中。

## 架構

瀏覽器經 Cloudflare Access 和 Tunnel 存取固定監聽 `127.0.0.1` 的 FastAPI。FastAPI 驗證每條路由的 JWT。SQLite 中繼資料、Drive File ID 對照及縮圖存放於本機 DATA_DIR。Drive 僅保存處理後的原尺寸 WebP，後端會在記憶體中以 16 MiB LRU 快取常用圖。圖片、縮圖與下載都走受保護的原站 API。

## 安裝及本機驗證

```powershell
git clone https://github.com/thank-you9527/expert-computing-machine.git
Set-Location expert-computing-machine
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe app.py
```

取得已核准並推送的部署版本後再 clone。保留既有 .env 和資料目錄。新安裝使用絕對 DATA_DIR，例如 `C:/MonkeyMemePrivate/data`，存放在具備備份的本機磁碟，避開 Google Drive、OneDrive 等同步資料夾。用 Windows ACL 限制資料、憑證和 Token 目錄，僅授權部署帳號及管理者。先用預設開發模式走一遍合成圖操作，並確認專用 APP_PORT 空閒。

## Google Drive

1. 在 Google Cloud 選定專用專案、啟用 Google Drive API，於 Google Auth Platform 設定品牌、Audience 與 Data Access，選擇符合帳號類型的內部或外部發佈。外部 Testing 須把自己的帳號加為測試使用者，廣域的帳戶存取權不在授權範圍內。
2. 建立 OAuth Client，應用程式類型選 **Desktop app**。將下載的 credentials JSON 放到私有資料夾，填寫 `GOOGLE_OAUTH_CREDENTIALS_PATH` 及另一個 `GOOGLE_OAUTH_TOKEN_PATH`。首次建立資料夾時留空 `GOOGLE_DRIVE_FOLDER_ID`。
3. 在部署機互動式登入，停止 MONKEY MEME 並執行下列命令。在系統瀏覽器確認帳號及 `drive.file` 權限。程式以本機 loopback 接收 OAuth 回呼、建立專屬 `MONKEY_MEME` 資料夾，並印出待填設定的 Folder ID。維持資料夾和檔案為 Restricted。使用原 OAuth client 及原 Google 使用者重新授權。

```powershell
.\.venv\Scripts\python.exe manage.py authorize-drive
```

填入 `GOOGLE_DRIVE_FOLDER_ID`。若有既有資料，先備份，再於停機狀態執行轉移。腳本保留本機原圖及縮圖，逐張驗證上傳內容，失敗後可重跑。SQLite 收藏表沿用 v0.1，Drive File ID 存到新的 `drive-index.sqlite3`。

```powershell
.\.venv\Scripts\python.exe manage.py migrate-to-drive
.\.venv\Scripts\python.exe manage.py check --drive
```

檢查成功後設 `STORAGE_BACKEND=google_drive`。Drive access token 過期時會自動透過 refresh token 更新。若遇到撤銷、`invalid_grant` 或外部 Testing 的七日 refresh token 到期，停止服務並重新執行 `authorize-drive`，保持原 Folder ID，再執行 `check --drive` 後重啟。Google OAuth 應用程式的發佈狀態請依 Google 的資格與帳號要求處理。

- [Google Desktop OAuth](https://developers.google.com/identity/protocols/oauth2/native-app)
- [Google OAuth refresh token 失效條件](https://developers.google.com/identity/protocols/oauth2)
- [Drive 上傳與預配檔案 ID](https://developers.google.com/workspace/drive/api/guides/manage-uploads)

## Cloudflare Access 與 Tunnel

1. 先在 Zero Trust 建立涵蓋整個部署 hostname 的 **Self-hosted** Access 應用。建立僅允許指定使用者或 IdP 群組的 Allow 原則，保護根路徑及所有子路徑。確認沒有 Bypass 或公開規則。
2. 在 .env 設 `APP_MODE=production`、`PUBLIC_HOST`（純 hostname）、`CF_ACCESS_ISSUER=https://你的-team.cloudflareaccess.com`（無尾斜線）、`CF_ACCESS_AUDIENCE`（Access 應用的 AUD tag）。保留選定的 `APP_PORT`、`DATA_DIR` 和 Drive 設定。正式模式缺少或填錯格式會拒絕啟動。
3. 啟動 `app.py` 後，在使用者指定的 Tunnel **新增一條** Published application 路由。部署子網域指向 `http://127.0.0.1:8765` 或選定的 APP_PORT，確保送給原站的 Host 是部署 hostname。可為此路由啟用 Protect with Access，設定相同 team 與 AUD。保留其他 routes、服務、DNS 記錄和 Tunnel 設定。已存在的 hostname 或連接埠衝突先請使用者處理。
4. 對此 hostname 設專屬 Cache Rule（Bypass cache），包含所有路徑，檢查沒有其他 Cache Everything 規則覆蓋。驗證 API 和圖片回應含 `Cache-Control: private, no-store`。只使用 HTTPS 公開網址，無須開 Windows 公開入站連接埠。
5. 用無痕視窗直接開首頁、搜尋 API、已知的縮圖及下載 URL，應先遇到 Access 登入或拒絕。用允許身分重測，確認讀寫和下載成功。從部署機以下列命令檢查原站的第二層保護，不帶 Access JWT 應得到 403。將變數改為部署值。

```powershell
$MemeHost = 'meme.example.com'
curl.exe -i -H "Host: $MemeHost" http://127.0.0.1:8765/api/memes
```

- [Cloudflare Self-hosted Access](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/)
- [Cloudflare Access JWT 驗證](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/)
- [Cloudflare Tunnel 路由](https://developers.cloudflare.com/tunnel/get-started/)
- [Cloudflare 原站設定](https://developers.cloudflare.com/tunnel/reference/origin-parameters/)

## Windows 自動啟動與維護

先從 PowerShell 確認 `app.py` 可正常啟動，再用工作排程器建立名為 `MONKEY MEME` 的工作。程式填 checkout 下 `.venv\Scripts\python.exe` 的絕對路徑，引數填 `app.py`，起始位置填 checkout。設定開機啟動、失敗後重試、不啟動第二個執行個體、取消預設的執行時間上限。使用有權讀私人設定及資料的部署帳號，可設定使用者未登入時仍執行。首次 Google 授權仍以互動式瀏覽器操作。更新程式、變更 .env 或重新授權後，停止並啟動此排程工作，確認沒有並行啟動的舊程序。既有 cloudflared 服務獨立維護。

## 備份、驗證及還原

1. 停止 MONKEY MEME。若要備份 Drive 原圖，先執行 `manage.py export-to-local`，逐張下載並校驗，已有本機檔案會逐字比較。若本機已有不同內容，工具會停止並保留該檔案。
2. 執行 `.\.venv\Scripts\python.exe manage.py backup C:\MonkeyMemePrivate\backups\snapshot-01`。使用新的備份目錄。工具用 SQLite Backup API 建立兩份 SQLite 的快照（若存在），檢查完整性、複製本機圖片並產生 `BACKUP_COMPLETE`。備份應受 ACL 及備份媒體保護。另用私有管道保留 .env 和所需 OAuth 憑證。
3. 還原時保持停機，把有完成標記的快照複製到新的 DATA_DIR。先保留目前資料。用原 Folder ID 和 Token 執行 `check --drive`，或用 `check` 驗證本機模式，再啟動。SQLite 快照與雲端內容需對應同一時間點。備份後刪除的 Drive 圖片可能需由原 Google 使用者從垃圾桶還原，垃圾桶保留期限以提供方政策為準。缺圖時可從已驗證且包含原圖的本機備份回復。

一致性檢查會報告缺少的索引圖、縮圖和未索引的活動 Drive 檔案，並以非零狀態碼結束。標記結果後先保留資料。重送同一原檔可恢復上傳已成功但回應不明的操作。若確認刪除入垃圾桶後服務中斷，重試刪除可完成索引更新。工具僅報告未索引的 Drive 檔案，由管理者核對來源後再處理。

## 本機回退

停止服務，備份並執行 `export-to-local` 及 `check`。確認每個索引都有本機影像後，將 `STORAGE_BACKEND=local` 並重啟。若仍經 Tunnel 服務，維持 `APP_MODE=production` 和所有 Access 設定。若回退成完全離線開發，先移除或停用 **本應用** 的 Tunnel 路由，再切換 `development`。回退後本機刪除不會同步到 Drive，日後切回 Drive 前執行轉移及對帳。若網路故障使匯出不可用，只能回復至包含本機圖檔的已驗證備份。

## Android 人工驗收

- 在 Android Chrome 以 HTTPS 和允許的身分登入。用「貼上圖片」讀取剪貼簿、允許或拒絕權限，驗證失敗提示及檔案選擇器替代方案。測相簿和檔案管理器的圖片。
- 上傳合成圖，確認預覽、縮圖、深色模式、窄版雙欄及 44 px 以上操作區。確認分批載入，點開大圖或下載時才取處理後原圖。
- 複製後貼到支援圖片的 App，檢查 PNG 和透明度。測試拒絕權限、原生分享、取消分享及直接下載 WebP。
- 測試搜尋、編輯、刪除確認及登入失效後重新登入。

## 故障排除

| 現象 | 檢查 |
| --- | --- |
| 400 或 403 | Tunnel 傳入的 Host、Access policy、team issuer、AUD、系統時鐘、Access JWT；瀏覽器寫入需使用正式網域的 HTTPS Origin。 |
| 411 或 413 | 檢查客戶端 Content-Length，上傳原檔不超過 12 MiB。 |
| 429 | 等候 Retry-After 後操作；本程式採單程序共用請求與寫入限額。 |
| Drive 503 | 查網路、OAuth 授權及專屬資料夾。寫入結果不明時先查收藏與一致性，避免直接刪除遠端檔案。 |
| 有索引但沒有圖片 | 比較同批的 SQLite、Drive ID 對照、Folder ID 和本機縮圖目錄。先備份，再執行一致性檢查。 |
| 服務啟動失敗 | 檢查 .env、存取權、APP_PORT 與儲存模式，從排程相同帳號跑前景程序確認。 |
