#!/bin/sh
set -eu
cd "$(dirname "$0")"
root=$(pwd -P)
pidfile="$root/bot-service.pid"

command_matches() {
    [ -f "$pidfile" ] || return 1
    read -r pid < "$pidfile" || [ -n "${pid:-}" ] || return 1
    case "$pid" in ''|*[!0-9]*) return 1 ;; esac
    ps -p "$pid" -o command= | grep -Fq "$root/telegram_bot.py"
}

python_bin() {
    if [ -x "$root/.venv/bin/python" ]; then
        printf '%s\n' "$root/.venv/bin/python"
    else
        command -v python3 || command -v python
    fi
}

case "${1:-start}" in
    start)
        if command_matches; then
            echo 'Telegram 機器人已在背景執行。'
            exit 0
        fi
        umask 077
        py=$(python_bin)
        nohup "$py" "$root/telegram_bot.py" > "$root/telegram-bot.log" 2>&1 < /dev/null &
        started=$!
        for _ in 1 2 3 4 5; do
            if command_matches; then
                echo 'Telegram 機器人已在背景啟動（記錄檔：telegram-bot.log）。'
                exit 0
            fi
            if ! kill -0 "$started" 2>/dev/null; then
                break
            fi
            sleep 1
        done
        echo '啟動未完成，請查看 telegram-bot.log。' >&2
        exit 1
        ;;
    stop)
        if command_matches; then
            kill -TERM "$pid"
            echo '已要求 Telegram 機器人安全停止。'
        else
            echo 'Telegram 機器人未執行。'
        fi
        ;;
    status)
        if command_matches; then
            echo "執行中（PID: $pid）"
        else
            echo '未執行。'
            exit 1
        fi
        ;;
    *)
        echo '用法：bot-service.sh start|stop|status' >&2
        exit 2
        ;;
esac
