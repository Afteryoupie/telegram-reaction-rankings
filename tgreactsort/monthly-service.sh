#!/bin/sh
set -eu
cd "$(dirname "$0")"
root=$(pwd -P)
pidfile="$root/monthly-server.pid"
command_matches() {
    [ -f "$pidfile" ] || return 1
    read -r pid < "$pidfile" || [ -n "${pid:-}" ] || return 1
    case "$pid" in ''|*[!0-9]*) return 1 ;; esac
    ps -p "$pid" -o command= | grep -Fq "$root/monthly_server.py"
}
case "${1:-start}" in
    start)
        if command_matches; then echo '排行榜已在背景執行。'; exit 0; fi
        umask 077
        nohup "$root/.venv/bin/python" "$root/monthly_server.py" > "$root/monthly-server.log" 2>&1 < /dev/null &
        started=$!
        for attempt in 1 2 3 4 5; do
            if command_matches; then echo '排行榜：http://127.0.0.1:18765/'; exit 0; fi
            if ! kill -0 "$started" 2>/dev/null; then break; fi
            sleep 1
        done
        echo '啟動未完成，請查看 monthly-server.log。' >&2; exit 1 ;;
    stop)
        if command_matches; then
            kill -TERM "$pid"
            echo '已要求排行榜安全停止。'
        else echo '排行榜未執行。'; fi ;;
    status) if command_matches; then echo '執行中：http://127.0.0.1:18765/'; else echo '未執行。'; exit 1; fi ;;
    *) echo '用法：monthly-service.sh start|stop|status' >&2; exit 2 ;;
esac
