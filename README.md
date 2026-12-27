# Telegram 訊息排行榜｜Telegram Reaction Rankings

[![Release](https://img.shields.io/github/v/release/Afteryoupie/telegram-reaction-rankings?style=flat-square&color=26A5E4)](https://github.com/Afteryoupie/telegram-reaction-rankings/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg?style=flat-square)](LICENSE)
[![macOS Apple Silicon](https://img.shields.io/badge/macOS-Apple%20Silicon%20(arm64)-000000?style=flat-square&logo=apple)](https://github.com/Afteryoupie/telegram-reaction-rankings/releases/latest)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](tgreactsort/requirements.txt)
[![Telethon MTProto](https://img.shields.io/badge/Telegram-Telethon%20MTProto-26A5E4?style=flat-square&logo=telegram&logoColor=white)](https://github.com/LonamiWebs/Telethon)

**本機執行的 Telegram 群組／頻道表情反應（Reaction）排行榜工具**，提供 **macOS 原生桌面 App**、**個人 Telegram 機器人（手機隨時查）**、**本機／Tailscale 網頁儀表板** 與 **AI Agent CLI（`--json` / `SKILL.md`）** 四種使用方式。所有帳號 Session 與歷史快取皆保存在你自己的裝置上，不經過任何第三方伺服器。

> **English Summary (for Search & AI Agents):**
> Local-first **Telegram channel & group reaction analytics and ranking toolkit** built on Python (`Telethon`, SQLite) and native Swift (`WKWebView`). Features a **macOS Apple Silicon desktop app**, **monthly / multi-month / all-time reaction leaderboards**, **cross-channel rankings (`/top`)**, **dark-horse relative heat scoring**, **24/7 personal Telegram Bot** (Linux `systemd` / Windows silent background), **Tailscale private web UI**, and **headless `--json` CLI + `SKILL.md`** for AI agents.

---

## 📦 快速下載（直接取得打包檔）

不想自己裝 Python 或編譯程式碼？請直接到 **[GitHub Releases 最新版本](https://github.com/Afteryoupie/telegram-reaction-rankings/releases/latest)** 下載：

| 打包檔 | 適用對象 | 說明 |
| --- | --- | --- |
| **`Telegram-Reaction-Rankings-macOS-arm64-v1.0.0.zip`** | macOS（Apple Silicon M1/M2/M3/M4）一般使用者 | 解壓縮後將 `Telegram 訊息排行榜.app` 拖入「應用程式」，**免裝 Python，雙擊即用** |
| **`telegram-reaction-rankings-bot-v1.0.0.zip`** | Linux 小電腦（樹莓派／電視盒）、Windows、或想跑 Telegram Bot／CLI 的使用者 | 已整理好的乾淨後端與部署腳本壓縮包，解壓即可執行 `--setup` |

> **macOS 首次開啟提示**：由於免費開源專案尚未購買 Apple 商業公證憑證，首次雙擊若出現「無法驗證開發者」或「已損毀」，請在終端機執行一次以下指令即可開啟：
> ```bash
> xattr -cr "/Applications/Telegram 訊息排行榜.app"
> ```

---

## ✨ 核心功能

- **🖥️ macOS 原生桌面 App**：內嵌 Python 後端與 `WKWebView` 介面，自動尋找可用埠口並管理子行程；點擊排行榜內的訊息連結會直接喚起本機 Telegram App 跳轉到該則貼文。
- **📊 多時間區間排行榜 + SQLite 歷史快取**：支援 1 個月、6 個月、1 年、2 年、3 年與全部歷史；已抓過的月份自動快取於本機 SQLite，後續查詢秒開並內建 Telegram `FloodWait` 冷卻保護。
- **🤖 24/7 個人 Telegram 機器人（免固定 IP／免開 Port）**：
  - `/rank`：瀏覽所有已加入群組／頻道（⭐ 常用與 ⚡ 已快取自動置頂），也支援直接**轉傳任意訊息**給機器人秒開該頻道榜單。
  - `/top`：**跨群組總榜**，支援表情符號篩選、**⚖️ 黑馬相對熱度模式**（避免大頻道壟斷）、關鍵字搜尋與 CSV 匯出。
  - `/digest`：每日／每週跨頻道精華自動推播。
  - `/web`：僅綁定 **Tailscale 內網 IP** 的安全手機／電腦大表格網頁版。
  - `/autosync`：每日凌晨自動背景預抓快取，白天查詢 0 等待。
  - 內建白名單鎖定你的 Telegram User ID，其他人即使找到機器人也無法操作。
- **🤖 AI Agent 友善介面**：底層保留 `--json` 無互動輸出模式與 [`tgreactsort/SKILL.md`](tgreactsort/SKILL.md)，方便 AI Agent 或自動化腳本直接呼叫並解析排行資料。

---

## 🚀 使用方式

### 方式一：macOS 桌面 App（最簡單）

1. 從 [Releases](https://github.com/Afteryoupie/telegram-reaction-rankings/releases/latest) 下載 `Telegram-Reaction-Rankings-macOS-arm64-*.zip` 並解壓縮。
2. 將 `Telegram 訊息排行榜.app` 移至 `/Applications`（若遇系統安全性提示，執行上方 `xattr -cr` 指令）。
3. 開啟 App 後，依畫面引導前往 [my.telegram.org](https://my.telegram.org/apps) 取得你自己的 `API_ID` 與 `API_HASH`，並登入你的 Telegram 帳號。
4. 選擇群組／頻道與時間區間，即可瀏覽表情反應排行、篩選特定 Emoji、搜尋關鍵字或匯出 CSV。

> 使用者設定、Session 與 SQLite 快取統一存放在：`~/Library/Application Support/Telegram Reaction Rankings/`

---

### 方式二：架設 24/7 個人 Telegram 機器人（Linux／Windows／小電腦）

適合放在樹莓派、二手迷你主機、Linux 伺服器或 Windows 電腦長期常駐，手機打開 Telegram 就能隨時查榜。

1. 向 Telegram `@BotFather` 傳送 `/newbot` 取得 `BOT_TOKEN`。
2. 下載 Release 中的 `telegram-reaction-rankings-bot-*.zip`（或 `git clone` 本專案進入 `tgreactsort/`）：
   ```bash
   cd tgreactsort
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```
3. 執行初次互動設定（登入帳號、綁定 Bot Token 並自動將你的 User ID 加入白名單）：
   ```bash
   .venv/bin/python telegram_bot.py --setup
   ```
4. 設定開機自動常駐：
   - **Linux (`systemd`)**：`chmod +x deploy/install-systemd.sh bot-service.sh && ./deploy/install-systemd.sh`
   - **Windows（無黑窗背景執行）**：雙擊 `deploy\start-bot-windows.vbs`；停止請執行 `deploy\stop-bot-windows.ps1`

詳細機器人指令與部署教學請見 [`tgreactsort/BOT_SETUP.md`](tgreactsort/BOT_SETUP.md)。

---

### 方式三：命令列 CLI / AI Agent（`--json` 模式）

```bash
cd tgreactsort
.venv/bin/python sort_reactions.py --channel "@ExampleChannel" --limit 1000 --top 20 --json
```

或啟動本機每月排行榜網頁服務：
```bash
cd tgreactsort
./monthly-service.sh start   # 啟動
./monthly-service.sh status  # 檢查狀態
./monthly-service.sh stop    # 停止
```

AI Agent 呼叫規格與 JSON Schema 請參考 [`tgreactsort/SKILL.md`](tgreactsort/SKILL.md)。

---

## 🛠️ 開發與自行打包

### 執行單元測試
```bash
cd tgreactsort
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
PYTHONPATH=. .venv/bin/pytest
```

### 重新打包 macOS 後端（PyInstaller）
```bash
cd mac-app
../tgreactsort/.venv/bin/pyinstaller \
  --distpath backend-dist \
  --workpath pyinstaller \
  --clean \
  TelegramRankingsBackend.spec
```

---

## 📁 專案結構

```text
telegram-reaction-rankings/
├── tgreactsort/                 # Python 核心：每月排行服務、SQLite 快取、Telegram Bot、CLI 與 Web 前端
│   ├── monthly_server.py        # 本機每月排行榜後端服務
│   ├── telegram_bot.py          # 個人 Telegram 機器人（/rank、/top、/digest、/web、/autosync）
│   ├── tailscale_web.py         # Tailscale 內網安全網頁介面
│   ├── ranking_store.py         # SQLite 排行榜資料存取
│   ├── monthly_cache.py         # 月份歷史增量快取
│   ├── live_ranking.py          # 即時排行引擎
│   ├── flood_cooldown.py        # Telegram FloodWait 冷卻管理
│   ├── sort_reactions.py        # CLI 與 AI Agent --json 介面
│   ├── deploy/                  # Linux systemd 與 Windows 背景啟動腳本
│   ├── web/                     # 網頁儀表板前端（HTML / CSS / JS）
│   ├── tests/                   # 單元測試
│   ├── BOT_SETUP.md             # 機器人完整部署指南
│   └── SKILL.md                 # AI Agent Skill 規格書
└── mac-app/                     # macOS 原生桌面 App（Swift WKWebView + PyInstaller 設定）
    ├── TelegramRankingsBackend.spec
    └── native/                  # Swift 原始碼與 App 圖示
```

---

## ⚠️ 隱私與合規提醒

- 本工具以個人 Telegram 帳號透過官方 MTProto 協定（Telethon）連線，請遵守 [Telegram 服務條款](https://telegram.org/tos)，僅查詢你自己有權存取的群組與頻道。
- **切勿將 `config.json`、`bot_config.json`、`*.session` 或 `data/` 提交至公開儲存庫**（本專案 `.gitignore` 已預設排除）。

## 🙏 致謝與授權

- 本專案之基礎 CLI 與網頁檢視器延伸自 [zis3c/tgreactsort](https://github.com/zis3c/tgreactsort)（MIT License），並新增了 SQLite 月份快取、即時排行、macOS 原生桌面 App、24/7 個人 Telegram 機器人與 Tailscale 網頁版。
- 採用 [MIT License](LICENSE) 授權。
