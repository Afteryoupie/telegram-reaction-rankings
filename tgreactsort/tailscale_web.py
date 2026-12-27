"""Embedded Tailscale-only web server sharing the bot's single TelegramRankings instance."""
import ipaddress
import json
import logging
import socket
import subprocess
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode, urlparse

from monthly_server import PERIOD_MONTHS, PORT, Handler, chat_info

log = logging.getLogger('tailscale_web')

TAILSCALE_IPV4_NET = ipaddress.ip_network('100.64.0.0/10')
TAILSCALE_IPV6_NET = ipaddress.ip_network('fd7a:115c:a1e0::/48')


def is_tailscale_or_loopback_ip(raw_ip):
    """Allow only loopback (127.0.0.0/8, ::1) or Tailscale WireGuard CGNAT addresses."""
    try:
        addr = ipaddress.ip_address((raw_ip or '').split('%')[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if addr.is_loopback:
        return True
    if isinstance(addr, ipaddress.IPv4Address):
        return addr in TAILSCALE_IPV4_NET
    return addr in TAILSCALE_IPV6_NET


def is_loopback_ip(raw_ip):
    try:
        addr = ipaddress.ip_address((raw_ip or '').split('%')[0])
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return addr.is_loopback
    except ValueError:
        return False


def detect_tailscale_info():
    """Auto-detect local Tailscale IPv4 and MagicDNS name if Tailscale is active."""
    info = {'ip': '', 'dns': ''}
    try:
        res = subprocess.run(
            ['tailscale', 'ip', '-4'],
            capture_output=True, text=True, timeout=2, check=False,
        )
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                candidate = line.strip()
                if is_tailscale_or_loopback_ip(candidate) and not is_loopback_ip(candidate):
                    info['ip'] = candidate
                    break
    except (OSError, subprocess.SubprocessError):
        pass

    try:
        res = subprocess.run(
            ['tailscale', 'status', '--json'],
            capture_output=True, text=True, timeout=2, check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout)
            dns_name = (data.get('Self') or {}).get('DNSName') or ''
            dns_name = dns_name.rstrip('.')
            if dns_name:
                info['dns'] = dns_name
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return info


def build_web_deep_link(base_url, chat_id='', month='', months=1, emoji=''):
    """Build a deep-link URL pre-selecting chat, month, range, and emoji in monthly.js."""
    if not base_url:
        return ''
    base = base_url.rstrip('/') + '/'
    params = {}
    if chat_id:
        params['chat'] = str(chat_id)
    if month:
        params['month'] = str(month)
    if months and int(months) != 1:
        params['months'] = str(int(months))
    if emoji:
        params['emoji'] = str(emoji)
    return f'{base}?{urlencode(params)}' if params else base


class TailscaleWebHandler(Handler):
    def _host_allowed(self, host_header):
        if not host_header:
            return False
        port = self.server.server_port
        suffix = f':{port}'
        if not host_header.endswith(suffix):
            return False
        hostname = host_header[: -len(suffix)].strip('[]').lower()
        if hostname in self.server.allowed_hosts:
            return True
        if hostname.endswith('.ts.net'):
            return True
        return is_tailscale_or_loopback_ip(hostname)

    def allowed(self):
        client_ip = self.client_address[0] if self.client_address else ''
        if not is_tailscale_or_loopback_ip(client_ip):
            return False
        host = self.headers.get('Host', '')
        if not self._host_allowed(host):
            return False
        origin = self.headers.get('Origin')
        return origin in (None, f'http://{host}', f'https://{host}')

    def do_GET(self):
        if not self.allowed():
            self.send_json({'error': '僅允許本機或 Tailscale 內網連線。'}, 403)
            return
        parsed = urlparse(self.path)
        if parsed.path == '/api/chats':
            rankings = self.server.rankings
            if rankings.is_busy():
                if rankings.dialogs:
                    self.send_json([chat_info(d) for d in rankings.dialogs.values()])
                    return
                cache_file = rankings.data_dir / 'dialogs_cache.json'
                if cache_file.is_file():
                    try:
                        self.send_json(json.loads(cache_file.read_text(encoding='utf-8')))
                        return
                    except (ValueError, OSError):
                        pass
            self.execute(rankings.load_dialogs())
            return
        super().do_GET()

    def do_POST(self):
        if not self.allowed():
            self.send_json({'error': '僅允許本機或 Tailscale 內網連線。'}, 403)
            return
        path = urlparse(self.path).path
        if path == '/api/auth':
            client_ip = self.client_address[0] if self.client_address else ''
            if not is_loopback_ip(client_ip):
                self.send_json({'error': '遠端連線不允許變更帳號登入狀態。'}, 403)
                return
            super().do_POST()
            return
        if path == '/api/rankings':
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if size < 1 or size > 4096:
                    raise ValueError
                body = json.loads(self.rfile.read(size))
                chat_id, month = body['chat_id'], body['month']
                months = body.get('months', 1)
                refresh_closed = bool(body.get('refresh_closed', False))
                if not isinstance(chat_id, str) or not isinstance(month, str) or type(months) is not int or months not in PERIOD_MONTHS:
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                self.send_json({'error': '請選擇群組／頻道及月份。'}, 400)
                return
            self.execute(self.server.rankings.start_job(chat_id, month, months, refresh_closed=refresh_closed))
            return
        super().do_POST()


class FreebindThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def server_bind(self):
        # On Linux, IP_FREEBIND (15) allows binding to the Tailscale IP at boot even if tailscale0 comes up seconds later.
        ip_freebind = getattr(socket, 'IP_FREEBIND', 15)
        try:
            self.socket.setsockopt(socket.SOL_IP, ip_freebind, 1)
        except OSError:
            pass
        super().server_bind()


class EmbeddedWebServer:
    def __init__(self, rankings, host='', port=PORT, dns_name=''):
        self.rankings = rankings
        self.host = host
        self.port = int(port)
        self.dns_name = dns_name
        self.httpd = None
        self.thread = None

    @property
    def base_url(self):
        if not self.host or self.port <= 0 or not self.httpd:
            return ''
        return f'http://{self.host}:{self.port}/'

    @property
    def remote_url(self):
        """Shareable Tailscale URL suitable for Telegram inline URL buttons (excludes loopback)."""
        if not self.base_url or is_loopback_ip(self.host) or self.host.lower() == 'localhost':
            return ''
        return self.base_url

    @property
    def dns_url(self):
        if not self.dns_name or self.port <= 0 or not self.httpd:
            return ''
        return f'http://{self.dns_name}:{self.port}/'

    def start(self):
        if self.port <= 0:
            return False
        ts_info = detect_tailscale_info()
        bind_host = self.host or ts_info.get('ip') or '127.0.0.1'
        if not self.dns_name:
            self.dns_name = ts_info.get('dns', '')
        try:
            httpd = FreebindThreadingHTTPServer((bind_host, self.port), TailscaleWebHandler)
        except OSError as exc:
            log.warning('無法綁定網頁伺服器於 %s:%s（%s）', bind_host, self.port, exc)
            return False
        self.host = bind_host
        httpd.rankings = self.rankings
        allowed = {bind_host.lower(), '127.0.0.1', 'localhost', socket.gethostname().lower()}
        if self.dns_name:
            allowed.add(self.dns_name.lower())
            allowed.add(self.dns_name.split('.')[0].lower())
        httpd.allowed_hosts = allowed
        self.httpd = httpd
        self.thread = threading.Thread(target=httpd.serve_forever, name='tailscale-web', daemon=True)
        self.thread.start()
        log.info('Tailscale 網頁版已啟動：%s', self.base_url)
        return True

    def stop(self):
        if self.httpd:
            try:
                self.httpd.shutdown()
                self.httpd.server_close()
            except OSError:
                pass
            self.httpd = None
