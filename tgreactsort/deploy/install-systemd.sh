#!/bin/sh
set -eu

cd "$(dirname "$0")/.."
project_dir=$(pwd -P)
run_user=${SUDO_USER:-$(id -un)}
python_bin="$project_dir/.venv/bin/python"

if [ ! -x "$python_bin" ]; then
    echo "找不到虛擬環境：$python_bin" >&2
    echo "請先執行：python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
    exit 1
fi

service_path="/etc/systemd/system/telegram-reaction-bot.service"
tmp_file=$(mktemp)
trap 'rm -f "$tmp_file"' EXIT

cat > "$tmp_file" <<EOF
[Unit]
Description=Telegram Reaction Rankings Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$run_user
WorkingDirectory=$project_dir
ExecStart=$python_bin $project_dir/telegram_bot.py --data-dir $project_dir
Restart=always
RestartSec=10
UMask=0077
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF

sudo install -m 644 "$tmp_file" "$service_path"
sudo systemctl daemon-reload
sudo systemctl enable --now telegram-reaction-bot.service
echo "✅ 已安裝並啟動開機自啟服務：telegram-reaction-bot.service"
echo "   檢視狀態：sudo systemctl status telegram-reaction-bot.service"
echo "   檢視日誌：journalctl -u telegram-reaction-bot.service -f"
