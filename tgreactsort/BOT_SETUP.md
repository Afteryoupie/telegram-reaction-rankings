# Telegram 訊息排行榜機器人部署指南（500 元小電腦適用）

將 `tgreactsort/` 放到任何能連上網的小電腦（Linux 電視盒、樹莓派、二手迷你主機或 Windows 小電腦），手機打開 Telegram 就能隨時查詢各群組／頻道的表情反應排行榜，**不需要固定 IP、不用開防火牆 Port、也不用買網域**。

---

## 步驟 1：向 @BotFather 申請機器人

1. 在手機 Telegram 搜尋 `@BotFather`，傳送 `/newbot`。
2. 依指示輸入顯示名稱與使用者名稱（必須以 `bot` 結尾，例如 `my_rank_helper_bot`）。
3. 複製 `@BotFather` 給你的 **BOT_TOKEN**（格式像 `123456789:AAH...`）。

---

## 步驟 2：把程式複製到小電腦並安裝套件

只需複製 `tgreactsort/` 資料夾（**不要複製**舊電腦上的 `session_name.session`，避免雙機同時連線互踢）。

### Linux（Debian / Ubuntu / Armbian / Raspberry Pi OS）

```bash
cd ~/tgreactsort
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### Windows

```powershell
cd C:\tgreactsort
python -m venv .venv
.venv\Scripts\pip.exe install -r requirements.txt
```

---

## 步驟 3：初次互動式設定（登入帳號 + 綁定 Bot Token + 自動設白名單）

在小電腦終端機執行一次：

```bash
# Linux
.venv/bin/python telegram_bot.py --setup

# Windows
.venv\Scripts\python.exe telegram_bot.py --setup
```

程式會依序引導你：
1. 輸入 `API_ID` 與 `API_HASH`（從 https://my.telegram.org/apps 取得）。
2. 登入你的個人 Telegram 帳號（手機號碼＋驗證碼，用來在背景讀取群組歷史與快取）。
3. 貼上剛剛向 `@BotFather` 申請的 `BOT_TOKEN`。
4. 自動把**你的 Telegram User ID** 寫入 `bot_config.json` 白名單（其他人就算找到你的機器人也完全無法使用）。

---

## 步驟 4：啟動並設定開機自動常駐

### 方式 A：Linux `systemd`（最推薦，斷網／重開機自動恢復）

直接執行一鍵安裝腳本（會自動填入你的帳號與目前路徑）：

```bash
chmod +x deploy/install-systemd.sh bot-service.sh
./deploy/install-systemd.sh
```

常用管理指令：
```bash
sudo systemctl status telegram-reaction-bot.service
sudo systemctl restart telegram-reaction-bot.service
sudo systemctl stop telegram-reaction-bot.service
journalctl -u telegram-reaction-bot.service -f
```

如果只是臨時背景啟動（不用 systemd），也可以直接用：
```bash
./bot-service.sh start
./bot-service.sh status
./bot-service.sh stop
```

### 方式 B：Windows 無黑窗背景啟動

- **啟動**：雙擊 `deploy\start-bot-windows.vbs`（會使用 `pythonw.exe` 在背景執行，不會跳出黑窗）。
- **開機自啟**：按 `Win + R` 輸入 `shell:startup`，將 `deploy\start-bot-windows.vbs` 的捷徑放進去。
- **安全停止**：執行 `powershell -ExecutionPolicy Bypass -File deploy\stop-bot-windows.ps1`。

---

## 手機端使用方式

打開你建立的機器人聊天視窗：
- 傳 `/rank`：瀏覽全部已加入的群組與頻道（⭐ 常用與 ⚡ 已快取自動排在最前面）。
- 直接輸入關鍵字（例如 `ASMR` 或 `/rank 關鍵字`）：快速篩選群組名稱。
- **轉傳任意群組／頻道訊息給機器人**：自動辨識該群組並直接開啟時間範圍選單。
- 傳 `/top`（或 `/top 關鍵字`）：**跨群組總榜**（從本機快取 0 秒彙整，支援**表情符號篩選**、**⚖️ 黑馬相對熱度模式**、**全部 vs ⭐ 常用範圍切換**、**跨群組關鍵字搜尋**與 **CSV 匯出**）。
- 傳 `/digest`：**每週／每日跨頻道精華自動推播**（可切換每週日／每天、09:00／21:00、熱門／黑馬模式，並支援「立即發送一期試看」）。
- 傳 `/web`：**Tailscale 手機／電腦完整網頁版**（與機器人共用同一份快取與連線，僅綁定安全的 Tailscale 內網 IP，任何榜單皆可點「🌐 網頁版」直接帶入群組與篩選條件開啟大表格）。
- 傳 `/cache`：查看已快取群組、月份範圍與佔用空間，一鍵秒開。
- 傳 `/autosync`：管理每日凌晨自動背景預抓排程（開啟／關閉、切換 03:00／04:00／06:00、立即預抓本月）。
- 傳 `/status`：查看目前背景同步進度、限流冷卻剩餘時間與快取統計。
- 排行榜結果頁支援：**👁 原貼文媒體直接預覽**（免跳出聊天室直接看圖片／影片／完整內文，防轉傳頻道亦自動擷取）、**🌐 一鍵開啟對應網頁版**、**表情篩選**、**🔍 關鍵字篩選**、**前往原訊息**、以及 **📥 匯出 CSV**。
