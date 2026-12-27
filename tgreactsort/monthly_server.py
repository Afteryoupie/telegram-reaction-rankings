"""Local Telegram monthly reaction rankings using the existing account session."""
import argparse
import asyncio
import json
import logging
import os
import signal
import sqlite3
import tempfile
import threading
import time
import types
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from telethon import TelegramClient, utils
from telethon.errors import FloodWaitError, SessionPasswordNeededError
from telethon.tl.types import ChatForbidden, ChannelForbidden

from monthly_cache import MonthSync, cache_path, month_segments, valid_metadata
from ranking_store import available_emojis, combine_stores, csv_chunks, load_metadata, ranking_page
from flood_cooldown import FloodCooldown
from live_ranking import LiveRanking

ROOT = Path(__file__).resolve().parent
WEB = ROOT / 'web'
LOCAL_HOST = '127.0.0.1'
PORT = 18765
PERIOD_MONTHS = (1, 6, 12, 24, 36, 0)


def month_bounds(month, months=1):
    if type(months) is not int or months not in PERIOD_MONTHS:
        raise ValueError('時間範圍僅支援 1 個月、6 個月、1 年、2 年、3 年或全部歷史。')
    if len(month) != 7:
        raise ValueError('請選擇有效的月份。')
    start = datetime.strptime(month, '%Y-%m')
    if start.strftime('%Y-%m') != month:
        raise ValueError('請選擇有效的月份。')
    next_month = datetime(start.year + (start.month == 12), start.month % 12 + 1, 1)
    if start.date() > datetime.now().date():
        raise ValueError('請選擇目前或之前的月份。')
    if months == 0:
        return None, next_month.astimezone(timezone.utc)
    # The selected month is the inclusive end of the range.
    first_month = start.year * 12 + start.month - months
    first_year, first_month_index = divmod(first_month, 12)
    # Naive local dates use the system's timezone at each boundary, including DST.
    first = datetime(first_year, first_month_index + 1, 1)
    return first.astimezone(timezone.utc), next_month.astimezone(timezone.utc)


def chat_info(dialog):
    entity = dialog.entity
    return {
        'id': str(utils.get_peer_id(entity)),
        'title': dialog.name,
        'kind': 'group' if dialog.is_group else 'channel',
    }


class LoginRequired(Exception):
    def __init__(self, stage):
        self.stage = stage


class TelegramRankings:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.cache_dir = data_dir / 'history-cache'
        self.account_id = None
        self.loop = asyncio.new_event_loop()
        self.client = None
        self.dialogs = {}
        self.external_dialogs = {}
        self.emoji_cache = {}
        self.jobs = {}
        self.temp_dir = tempfile.TemporaryDirectory(prefix='telegram-rankings-')
        self.lock = None
        self.login_phone = None
        self.login_code_hash = None
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def submit(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    async def connect(self, require_auth=True):
        if self.client is None:
            config_file = self.data_dir / 'config.json'
            if not config_file.is_file():
                raise LoginRequired('credentials')
            config = json.loads(config_file.read_text())
            self.client = TelegramClient(str(self.data_dir / 'session_name'), config['API_ID'], config['API_HASH'], flood_sleep_threshold=0)
            self.lock = asyncio.Lock()
        if not self.client.is_connected():
            await self.client.connect()
        if require_auth and not await self.client.is_user_authorized():
            raise LoginRequired('phone')

    async def login(self, body):
        step = body.get('step')
        if step == 'credentials':
            api_id = str(body.get('api_id', '')).strip()
            api_hash = str(body.get('api_hash', '')).strip()
            if not api_id.isdecimal() or int(api_id) <= 0 or len(api_hash) != 32 or any(c not in '0123456789abcdefABCDEF' for c in api_hash):
                raise ValueError('請輸入有效的 API ID 及 API Hash。')
            config_file = self.data_dir / 'config.json'
            if config_file.exists():
                raise ValueError('已存在 API 憑證。請重新載入頁面。')
            config_file.write_text(json.dumps({'API_ID': int(api_id), 'API_HASH': api_hash}))
            config_file.chmod(0o600)
            return {'stage': 'phone'}
        await self.connect(require_auth=False)
        async with self.lock:
            if step == 'phone':
                phone = str(body.get('phone', '')).strip()
                if not phone.startswith('+') or not phone[1:].isdigit():
                    raise ValueError('請輸入含國碼的手機號碼，例如 +886…')
                sent = await self.client.send_code_request(phone)
                self.login_phone, self.login_code_hash = phone, sent.phone_code_hash
                return {'stage': 'code'}
            if step == 'code' and self.login_phone:
                try:
                    await self.client.sign_in(phone=self.login_phone, code=str(body.get('code', '')).strip(), phone_code_hash=self.login_code_hash)
                except SessionPasswordNeededError:
                    return {'stage': 'password'}
            elif step == 'password' and self.login_phone:
                await self.client.sign_in(password=str(body.get('password', '')))
            else:
                raise ValueError('請先輸入手機號碼並取得驗證碼。')
            if not await self.client.is_user_authorized():
                raise ValueError('登入尚未完成，請重試。')
            self.login_phone = self.login_code_hash = None
            return {'stage': 'done'}

    async def load_dialogs(self):
        await self.connect()
        async with self.lock:
            self.account_id = (await self.client.get_me()).id
            dialogs = await self.client.get_dialogs()
            self.dialogs = {
                str(utils.get_peer_id(d.entity)): d for d in dialogs
                if (d.is_group or d.is_channel)
                and not getattr(d.entity, 'left', False)
                and not isinstance(d.entity, (ChatForbidden, ChannelForbidden))
            }
            return [chat_info(d) for d in self.dialogs.values()]

    async def resolve_public_chat(self, ref):
        """Resolve a public channel/group by @username or t.me link without subscribing."""
        clean = str(ref or '').strip()
        for prefix in ('https://t.me/', 'http://t.me/', 't.me/'):
            if clean.lower().startswith(prefix):
                clean = clean[len(prefix):]
                break
        clean = clean.split('?', 1)[0].split('/', 1)[0].lstrip('@').strip()
        if not clean:
            raise ValueError('請提供有效的公開頻道 @username 或 t.me 連結。')
        await self.connect()
        async with self.lock:
            if self.account_id is None:
                self.account_id = (await self.client.get_me()).id
            entity = await self.client.get_entity(clean)
            title = getattr(entity, 'title', None)
            if not title:
                raise ValueError('這不是公開頻道或群組，無法加入追蹤。')
            cid = str(utils.get_peer_id(entity))
            is_group = bool(getattr(entity, 'megagroup', False) or getattr(entity, 'gigagroup', False) or not getattr(entity, 'broadcast', False))
            wrapper = types.SimpleNamespace(entity=entity, name=title, is_group=is_group)
            self.external_dialogs[cid] = wrapper
            info = chat_info(wrapper)
            info['username'] = getattr(entity, 'username', None) or clean
            info['watched'] = True
            return info

    def is_busy(self):
        return bool(self.lock and self.lock.locked())

    def resolve_cached_account_id(self):
        if self.account_id:
            return int(self.account_id)
        if self.cache_dir.is_dir():
            numeric_dirs = [p.name for p in self.cache_dir.iterdir() if p.is_dir() and p.name.isdecimal()]
            if len(numeric_dirs) == 1:
                return int(numeric_dirs[0])
        return None

    def cached_chat_details(self, account_id=None):
        """Return {chat_id: {'months': [...], 'bytes': int}} from local disk cache."""
        aid = account_id or self.resolve_cached_account_id()
        if not aid:
            return {}
        root = self.cache_dir / str(int(aid))
        if not root.is_dir():
            return {}
        details = {}
        for chat_dir in root.iterdir():
            if not chat_dir.is_dir():
                continue
            files = [p for p in chat_dir.glob('*.sqlite3') if not p.name.startswith('.') and len(p.name) >= 7]
            if not files:
                continue
            months = sorted({p.name[:7] for p in files})
            total_bytes = sum(p.stat().st_size for p in files)
            details[chat_dir.name] = {'months': months, 'bytes': total_bytes}
        return details

    def cached_chat_months(self, account_id=None):
        """Return {chat_id: [YYYY-MM, ...]} from local disk cache without touching Telegram."""
        return {cid: info['months'] for cid, info in self.cached_chat_details(account_id).items()}

    async def start_job(self, chat_id, month, months=1, *, refresh_closed=True, cache_only=False, chat_meta=None):
        bounds = month_bounds(month, months)
        dialog = self.dialogs.get(chat_id) or self.external_dialogs.get(chat_id)
        if dialog is None and not cache_only and chat_meta and chat_meta.get('username'):
            await self.resolve_public_chat(chat_meta['username'])
            dialog = self.external_dialogs.get(chat_id)
        if dialog is None and not (cache_only and chat_meta):
            raise ValueError('請從已加入的群組／頻道或未訂閱追蹤清單選擇。')
        # Keep finished jobs briefly to permit retries of the polling request.
        cutoff = time.monotonic() - 600
        for job_id, job in list(self.jobs.items()):
            if job.get('finished', cutoff + 1) < cutoff:
                self.remove_job(job_id)
        # Only retain the two newest finished results to limit memory use.
        finished = sorted((key for key, job in self.jobs.items() if 'finished' in job), key=lambda key: self.jobs[key]['finished'], reverse=True)
        for key in finished[2:]:
            self.remove_job(key)
        if not cache_only and sum(j['status'] in ('queued', 'running', 'waiting', 'finalizing', 'reading_cache') for j in self.jobs.values()) >= 4:
            raise ValueError('查詢正在進行中，請稍候或取消舊的查詢。')
        job_id = uuid.uuid4().hex
        job = {'status': 'queued', 'scanned': 0, 'reacted': 0,
               'cache_count': 0, 'new': 0, 'checked': 0, 'changed': 0,
               'db_path': Path(self.temp_dir.name) / f'{job_id}.sqlite3',
               'cached_path': Path(self.temp_dir.name) / f'{job_id}-cached.sqlite3'}
        self.jobs[job_id] = job
        if cache_only:
            info = chat_info(dialog) if dialog is not None else chat_meta
            job['task'] = asyncio.create_task(self.load_cache_only(job, info, month, months, bounds))
        else:
            job['task'] = asyncio.create_task(self.fetch_month(job, dialog, month, months, bounds, refresh_closed=refresh_closed))
        return {'id': job_id}

    async def load_cache_only(self, job, info, month, months, bounds):
        """Build a ranking purely from local SQLite cache without acquiring the Telegram lock."""
        try:
            start, end = bounds
            if self.account_id is None:
                await self.connect()
                if self.account_id is None:
                    self.account_id = (await self.client.get_me()).id
            if start is None:
                chat_dir = self.cache_dir / str(self.account_id) / str(int(info['id']))
                valid_items = []
                if chat_dir.is_dir():
                    for p in sorted(chat_dir.glob('*.sqlite3')):
                        meta = load_metadata(p)
                        if meta and meta['start'] < end.isoformat():
                            valid_items.append((p, meta))
                valid_items.sort(key=lambda item: item[1]['start'])
                if not valid_items:
                    job.update(status='error', error='此群組尚無本機快取，請點選一般同步抓取。')
                    return
                start = datetime.fromisoformat(valid_items[0][1]['start'])
                segments = valid_items
            else:
                segments = [(cache_path(self.cache_dir, self.account_id, info['id'], a, b), a, b) for a, b in month_segments(start, end)]
                known = [(path, valid_metadata(path, a, b)) for path, a, b in segments]
                valid_items = [(path, meta) for path, meta in known if meta]
                if not valid_items:
                    job.update(status='error', error='此時間範圍尚無本機快取，請點選一般同步抓取。')
                    return
            paths = [p for p, _ in valid_items]
            metas = [m for _, m in valid_items]
            result = await self.snapshot(paths, metas, job['db_path'], info, month, months, start, cached=True)
            result['complete'] = len(valid_items) == len(segments)
            result['cached_months'] = len(valid_items)
            result['total_months'] = len(segments)
            job.update(status='done', result=result, scanned=result['scanned'], reacted=result['reacted'], cache_count=result['scanned'])
        except Exception as error:
            logging.exception('Cache-only query failed')
            job.update(status='error', error=f'讀取快取失敗（{type(error).__name__}）。')
        finally:
            job['finished'] = time.monotonic()
            job.pop('task', None)

    def remove_job(self, job_id):
        job = self.jobs.pop(job_id, None)
        if job:
            for key in ('db_path', 'cached_path'):
                if job.get(key):
                    job[key].unlink(missing_ok=True)

    async def snapshot(self, paths, metadata, destination, info, month, months, start, cached=False):
        reacted, emojis = await asyncio.to_thread(combine_stores, paths, destination)
        return {
            'chat': info, 'month': month, 'months': months,
            'start_month': start.astimezone().strftime('%Y-%m'),
            'scanned': sum(int(meta['scanned']) for meta in metadata), 'reacted': reacted,
            'complete': True, 'cached': cached, 'emojis': emojis,
            'fetched_at': min(meta['synced_at'] for meta in metadata) if cached else datetime.now().astimezone().isoformat(),
        }

    async def flush_live(self, live):
        while True:
            await asyncio.sleep(.5)
            live.publish()

    async def fetch_month(self, job, dialog, month, months, bounds, refresh_closed=True):
        live = None
        publisher = None
        try:
            await self.connect()
            start, end = bounds
            info = chat_info(dialog)
            async with self.lock:
                if self.account_id is None:
                    self.account_id = (await self.client.get_me()).id
                if start is None:
                    earliest = await self.client.get_messages(dialog.entity, limit=1, reverse=True)
                    if earliest and earliest[0] and getattr(earliest[0], 'date', None):
                        first_dt = earliest[0].date.astimezone()
                        start = datetime(first_dt.year, first_dt.month, 1).astimezone(timezone.utc)
                    if start is None or start >= end:
                        end_dt = datetime.strptime(month, '%Y-%m')
                        start = datetime(end_dt.year, end_dt.month, 1).astimezone(timezone.utc)
                segments = [(cache_path(self.cache_dir, self.account_id, info['id'], a, b), a, b) for a, b in month_segments(start, end)]
                paths = [item[0] for item in segments]
                metadata = [valid_metadata(path, a, b) for path, a, b in segments]
                job['cache_count'] = sum(int(meta['scanned']) for meta in metadata if meta)
                job['status'] = 'reading_cache'
                known_paths = [path for path, meta in zip(paths, metadata) if meta]
                reacted, emojis = await asyncio.to_thread(combine_stores, known_paths, job['db_path'], True)
                live = LiveRanking(job['db_path'], job, info, month, months, start, job['cache_count'], reacted, emojis)
                publisher = asyncio.create_task(self.flush_live(live))
                if all(metadata):
                    job['cached_result'] = await self.snapshot(paths, metadata, job['cached_path'], info, month, months, start, cached=True)
                job['status'] = 'running'
                cooldown = FloodCooldown(self.cache_dir / str(self.account_id) / 'flood-cooldown.json')
                sync = MonthSync(self.client, dialog.entity, info['id'], self.emoji_cache, job, live=live, cooldown=cooldown)
                await sync.honor_cooldown()
                updated = []
                for (path, a, b), meta in zip(segments, metadata):
                    updated.append(await sync.sync(path, a, b, meta, refresh_closed=refresh_closed))
                job['status'] = 'finalizing'
                publisher.cancel()
                await asyncio.gather(publisher, return_exceptions=True)
                publisher = None
                live.close()
                live = None
                final_emojis = await asyncio.to_thread(available_emojis, job['db_path'])
                preview = job['live_result']
                result = {**preview, 'live': False, 'complete': True, 'emojis': final_emojis,
                          'scanned': sum(int(meta['scanned']) for meta in updated),
                          'fetched_at': datetime.now().astimezone().isoformat()}
            result.update(cache_count=job['cache_count'], new=job['new'], checked=job['checked'], changed=job['changed'])
            job.update(status='done', result=result, scanned=result['scanned'], reacted=result['reacted'])
        except asyncio.CancelledError:
            job['status'] = 'cancelled'
        except sqlite3.OperationalError as error:
            logging.exception('Ranking database error')
            message = '磁碟空間不足，請釋放空間後再試。' if getattr(error, 'sqlite_errorcode', None) == sqlite3.SQLITE_FULL else '本機資料庫發生錯誤，請重新擷取。'
            job.update(status='error', error=message)
        except Exception as error:
            logging.exception('History query failed')
            job.update(status='error', error=f'無法擷取訊息（{type(error).__name__}），請稍後重新整理。')
        finally:
            if publisher:
                publisher.cancel()
                await asyncio.gather(publisher, return_exceptions=True)
            if live:
                try:
                    live.close()
                except sqlite3.Error:
                    logging.exception('Could not finalize partial ranking')
            if not job.get('live_result') and job['status'] != 'done':
                job['db_path'].unlink(missing_ok=True)
            if not job.get('cached_result'):
                job['cached_path'].unlink(missing_ok=True)
            job['finished'] = time.monotonic()
            job.pop('task', None)
            job.pop('resume_at', None)

    def result_for(self, job_id, cached=False, live=False):
        job = self.jobs.get(job_id)
        if job and live and job.get('live_result'):
            return job['db_path'], job['result'] if job['status'] == 'done' else job['live_result']
        if job and cached and job.get('cached_result'):
            return job['cached_path'], job['cached_result']
        if job and job['status'] == 'done':
            return job['db_path'], job['result']
        raise ValueError('排行榜尚未完成或已過期，請重新擷取。')

    async def get_page(self, job_id, emoji, offset, cached=False, live=False, keyword=''):
        path, _ = self.result_for(job_id, cached, live)
        return await asyncio.to_thread(ranking_page, path, emoji, offset, 20, keyword)

    async def export_info(self, job_id, cached=False, live=False):
        return self.result_for(job_id, cached, live)

    async def job_status(self, job_id):
        job = self.jobs.get(job_id)
        if not job:
            raise ValueError('查詢已過期，請重新擷取。')
        return {k: v for k, v in job.items() if k not in ('task', 'finished', 'db_path', 'cached_path')}

    async def cancel_job(self, job_id):
        job = self.jobs.get(job_id, {})
        task = job.get('task')
        if task:
            job.update(status='cancelled', finished=time.monotonic())
            task.cancel()
        return {'ok': True}

    async def disconnect(self):
        tasks = [job['task'] for job in self.jobs.values() if 'task' in job]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self.client:
            await self.client.disconnect()
        self.temp_dir.cleanup()


class Handler(BaseHTTPRequestHandler):
    server_version = 'TelegramRankings/1.0'
    def log_message(self, *_):
        pass

    def send_data(self, data, content_type, status=200):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_json(self, data, status=200):
        self.send_data(json.dumps(data, ensure_ascii=False).encode(), 'application/json; charset=utf-8', status)

    def allowed(self):
        expected = f'{LOCAL_HOST}:{self.server.server_port}'
        return self.headers.get('Host') == expected and self.headers.get('Origin') in (None, f'http://{expected}')

    def execute(self, coroutine):
        try:
            result = self.server.rankings.submit(coroutine).result(timeout=90)
            self.send_json(result)
        except LoginRequired as error:
            self.send_json({'error': '請登入 Telegram 帳號。', 'auth': error.stage}, 401)
        except ValueError as error:
            self.send_json({'error': str(error)}, 400)
        except Exception as error:
            logging.exception('Local request failed')
            self.send_json({'error': f'無法連線或取得資料（{type(error).__name__}），請重試。'}, 503)

    def do_GET(self):
        if not self.allowed():
            self.send_json({'error': '僅允許本機連線。'}, 403)
            return
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        pages = {
            '/': ('monthly.html', 'text/html; charset=utf-8'),
            '/web/view_results.html': ('monthly.html', 'text/html; charset=utf-8'),
            '/monthly.js': ('monthly.js', 'application/javascript; charset=utf-8'),
            '/monthly.css': ('monthly.css', 'text/css; charset=utf-8'),
        }
        if path in pages:
            filename, content_type = pages[path]
            self.send_data((WEB / filename).read_bytes(), content_type)
        elif path == '/api/chats':
            self.execute(self.server.rankings.load_dialogs())
        elif path.startswith('/api/jobs/'):
            parts = path.strip('/').split('/')
            if len(parts) == 3:
                self.execute(self.server.rankings.job_status(parts[2]))
            elif len(parts) == 4 and parts[3] == 'page':
                try:
                    offset = int(query.get('offset', ['0'])[0])
                    if offset < 0:
                        raise ValueError
                except ValueError:
                    self.send_json({'error': '頁碼不正確。'}, 400)
                    return
                self.execute(self.server.rankings.get_page(parts[2], query.get('emoji', [''])[0], offset, query.get('cached', ['0'])[0] == '1', query.get('live', ['0'])[0] == '1'))
            elif len(parts) == 4 and parts[3] == 'csv':
                self.export_csv(parts[2], query.get('emoji', [''])[0], query.get('cached', ['0'])[0] == '1', query.get('live', ['0'])[0] == '1')
            else:
                self.send_json({'error': '找不到頁面。'}, 404)
        else:
            self.send_json({'error': '找不到頁面。'}, 404)

    def export_csv(self, job_id, emoji, cached=False, live=False):
        try:
            path, result = self.server.rankings.submit(self.server.rankings.export_info(job_id, cached, live)).result(timeout=90)
            months = result['month'] if result['start_month'] == result['month'] else f"{result['start_month']}至{result['month']}"
            filename = f"{result['chat']['title']}-{months}-{emoji or '全部反應'}{'-快取' if result.get('cached') else '-部分結果' if not result.get('complete') else ''}.csv"
            filename = ''.join('_' if c in '/\\:' or ord(c) < 32 else c for c in filename)
            chunks = csv_chunks(path, emoji)
            first = next(chunks)
        except (ValueError, sqlite3.Error):
            self.send_json({'error': '無法取得排行榜，請重新擷取。'}, 400)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/csv; charset=utf-8')
        self.send_header('Content-Disposition', f"attachment; filename=rankings.csv; filename*=UTF-8''{quote(filename)}")
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        try:
            self.wfile.write(first)
            for chunk in chunks:
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            chunks.close()

    def do_POST(self):
        if not self.allowed():
            self.send_json({'error': '僅允許本機連線。'}, 403)
            return
        path = urlparse(self.path).path
        if path == '/api/auth':
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 1 <= size <= 4096:
                    raise ValueError
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError
            except (ValueError, TypeError):
                self.send_json({'error': '登入資料格式有誤。'}, 400)
                return
            self.execute(self.server.rankings.login(body))
        elif path == '/api/rankings':
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if size < 1 or size > 4096:
                    raise ValueError
                body = json.loads(self.rfile.read(size))
                chat_id, month = body['chat_id'], body['month']
                months = body.get('months', 1)
                if not isinstance(chat_id, str) or not isinstance(month, str) or type(months) is not int or months not in PERIOD_MONTHS:
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                self.send_json({'error': '請選擇群組／頻道及月份。'}, 400)
                return
            self.execute(self.server.rankings.start_job(chat_id, month, months))
        elif path.startswith('/api/cancel/'):
            self.execute(self.server.rankings.cancel_job(path.rsplit('/', 1)[-1]))
        else:
            self.send_json({'error': '找不到頁面。'}, 404)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=PORT)
    parser.add_argument('--data-dir', type=Path, default=ROOT)
    parser.add_argument('--parent-pid', type=int)
    args = parser.parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    pid_file = args.data_dir / 'monthly-server.pid'
    server = ThreadingHTTPServer((LOCAL_HOST, args.port), Handler)
    server.rankings = TelegramRankings(args.data_dir)
    pid_file.write_text(str(os.getpid()))
    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if args.parent_pid:
        def watch_parent():
            while os.getppid() == args.parent_pid:
                time.sleep(1)
            stop()
        threading.Thread(target=watch_parent, daemon=True).start()
    print(f'排名工具：http://{LOCAL_HOST}:{server.server_port}', flush=True)
    print(f'READY {server.server_port}', flush=True)
    try:
        server.serve_forever()
    finally:
        server.rankings.submit(server.rankings.disconnect()).result(timeout=15)
        server.rankings.loop.call_soon_threadsafe(server.rankings.loop.stop)
        server.server_close()
        pid_file.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
