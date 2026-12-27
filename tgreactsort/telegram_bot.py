"""Telegram Bot interface for querying monthly reaction rankings from mobile."""
import argparse
import asyncio
import getpass
import html
import io
import json
import logging
import os
import re
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from telethon import Button, TelegramClient, events
from telethon.errors import ChatForwardsRestrictedError, MessageNotModifiedError

from flood_cooldown import FloodCooldown
from monthly_cache import cache_path, month_segments, valid_metadata
from monthly_server import PERIOD_MONTHS, PORT, TelegramRankings, month_bounds
from ranking_store import (
    SENTIMENT_NEGATIVE,
    SENTIMENT_POSITIVE,
    cross_chat_csv_chunks,
    cross_chat_top,
    csv_chunks,
    load_metadata,
)
from tailscale_web import EmbeddedWebServer, build_web_deep_link

ROOT = Path(__file__).resolve().parent
BOT_CONFIG_NAME = 'bot_config.json'
BOT_PREFS_NAME = 'bot_prefs.json'
DIALOGS_CACHE_NAME = 'dialogs_cache.json'
BOT_SESSION_NAME = 'bot_session'
CHATS_PER_PAGE = 8
ITEMS_PER_PAGE = 10
MAX_EMOJIS_SHOWN = 7
MAX_MESSAGE_LEN = 4000
PROGRESS_INTERVAL = 2.5
AUTOSYNC_MAX_CHATS = 15
IDLE_CACHE_DELAY_SECONDS = 180
IDLE_CACHE_INTERVAL_SECONDS = 90
IDLE_REFRESH_HOURS = 12
PREVIEW_MAX_BYTES = 15 * 1024 * 1024

DEFAULT_AUTOSYNC = {
    'enabled': True,
    'idle_cache': True,
    'hour': 4,
    'minute': 0,
    'last_run': '',
    'last_summary': '',
    'idle_last_chat': '',
    'idle_last_at': '',
}

DEFAULT_DIGEST = {
    'enabled': True,
    'frequency': 'weekly',  # 'weekly' (每週日) or 'daily' (每天)
    'weekday': 6,           # 0=Mon .. 6=Sun
    'hour': 21,
    'minute': 0,
    'scope': 'all',         # 'all' or 'favorites'
    'mode': 'hot',          # 'hot' or 'darkhorse'
    'last_sent': '',
}

log = logging.getLogger('telegram_bot')


def recent_months(count=12, now=None):
    """Return the most recent `count` YYYY-MM strings, newest first."""
    current = now or datetime.now()
    year, month = current.year, current.month
    result = []
    for _ in range(count):
        result.append(f'{year:04d}-{month:02d}')
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    return result


def parse_user_ids(raw):
    """Parse allowed user IDs from list, int, or comma-separated string."""
    if raw is None:
        return set()
    if isinstance(raw, int):
        return {raw}
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(',') if part.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        raise ValueError('ALLOWED_USER_IDS 格式錯誤，請填寫數字清單。')
    ids = set()
    for item in items:
        try:
            value = int(item)
        except (TypeError, ValueError) as exc:
            raise ValueError(f'無效的使用者 ID：{item}') from exc
        if value <= 0:
            raise ValueError(f'無效的使用者 ID：{item}')
        ids.add(value)
    return ids


def validate_bot_token(token):
    token = (token or '').strip()
    if not re.fullmatch(r'\d{5,20}:[A-Za-z0-9_-]{20,}', token):
        raise ValueError('BOT_TOKEN 格式不正確，請從 @BotFather 複製完整 Token。')
    return token


def load_bot_config(data_dir):
    """Load bot token and allowed user IDs from env vars or bot_config.json."""
    config_path = Path(data_dir) / BOT_CONFIG_NAME
    data = {}
    if config_path.is_file():
        data = json.loads(config_path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError(f'{BOT_CONFIG_NAME} 內容必須是 JSON 物件。')
    token = os.environ.get('TG_BOT_TOKEN') or data.get('BOT_TOKEN')
    token = validate_bot_token(token)
    env_users = os.environ.get('TG_ALLOWED_USER_IDS')
    allowed = parse_user_ids(env_users if env_users is not None else data.get('ALLOWED_USER_IDS'))
    return {'BOT_TOKEN': token, 'ALLOWED_USER_IDS': allowed}


def load_api_credentials(data_dir):
    config_path = Path(data_dir) / 'config.json'
    if not config_path.is_file():
        raise ValueError(f'找不到 {config_path}，請先執行 --setup 完成帳號登入。')
    data = json.loads(config_path.read_text(encoding='utf-8'))
    api_id = int(data['API_ID'])
    api_hash = str(data['API_HASH']).strip()
    return api_id, api_hash


def load_prefs(data_dir):
    path = Path(data_dir) / BOT_PREFS_NAME
    prefs = {
        'favorites': [],
        'watched_chats': [],
        'auto_sync': dict(DEFAULT_AUTOSYNC),
        'digest': dict(DEFAULT_DIGEST),
    }
    if not path.is_file():
        return prefs
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, dict):
            favs = data.get('favorites', [])
            if isinstance(favs, list):
                prefs['favorites'] = [str(x) for x in favs if isinstance(x, (str, int))]
            watched = data.get('watched_chats', [])
            if isinstance(watched, list):
                prefs['watched_chats'] = [
                    w for w in watched if isinstance(w, dict) and w.get('id') and w.get('username')
                ]
            raw_as = data.get('auto_sync')
            if isinstance(raw_as, dict):
                merged_as = dict(DEFAULT_AUTOSYNC)
                merged_as.update({k: raw_as[k] for k in DEFAULT_AUTOSYNC if k in raw_as})
                prefs['auto_sync'] = merged_as
            raw_dg = data.get('digest')
            if isinstance(raw_dg, dict):
                merged_dg = dict(DEFAULT_DIGEST)
                merged_dg.update({k: raw_dg[k] for k in DEFAULT_DIGEST if k in raw_dg})
                prefs['digest'] = merged_dg
    except (ValueError, OSError):
        pass
    return prefs


def save_prefs(data_dir, prefs):
    path = Path(data_dir) / BOT_PREFS_NAME
    path.write_text(json.dumps(prefs, ensure_ascii=False, indent=2), encoding='utf-8')
    try:
        path.chmod(0o600)
    except OSError:
        pass


def load_favorites(data_dir):
    return load_prefs(data_dir)['favorites']


def save_favorites(data_dir, favorites):
    prefs = load_prefs(data_dir)
    prefs['favorites'] = list(favorites)
    save_prefs(data_dir, prefs)


def load_dialogs_cache(data_dir):
    path = Path(data_dir) / DIALOGS_CACHE_NAME
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, list) else []
    except (ValueError, OSError):
        return []


def save_dialogs_cache(data_dir, chats):
    path = Path(data_dir) / DIALOGS_CACHE_NAME
    path.write_text(json.dumps(chats, ensure_ascii=False), encoding='utf-8')
    try:
        path.chmod(0o600)
    except OSError:
        pass


def sort_chats_with_favorites(chats, favorites, cached_map=None):
    fav_rank = {cid: idx for idx, cid in enumerate(favorites)}
    cached_map = cached_map or {}
    return sorted(
        chats,
        key=lambda c: (
            0 if c['id'] in fav_rank else (1 if c['id'] in cached_map else 2),
            fav_rank.get(c['id'], 0),
            -len(cached_map.get(c['id'], ())),
        ),
    )


def filter_chats(chats, query='', favorites=None, cached_map=None):
    ordered = sort_chats_with_favorites(chats, favorites or [], cached_map=cached_map)
    needle = (query or '').strip().lower()
    if not needle:
        return ordered
    return [c for c in ordered if needle in c['title'].lower() or needle in str(c['id'])]


def truncate_text(text, max_len=90):
    compact = ' '.join((text or '').split())
    if not compact:
        return '（無文字內容／媒體訊息）'
    if len(compact) <= max_len:
        return compact
    return compact[: max_len - 1] + '…'


def format_bytes(num_bytes):
    if num_bytes >= 1024 * 1024:
        return f'{num_bytes / (1024 * 1024):.1f} MB'
    if num_bytes >= 1024:
        return f'{num_bytes / 1024:.0f} KB'
    return f'{num_bytes} B'


def format_duration(seconds):
    total = max(0, int(round(seconds)))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f'{hours} 小時 {mins} 分 {secs} 秒'
    if mins:
        return f'{mins} 分 {secs} 秒'
    return f'{secs} 秒'


def format_resume_at(resume_at, now=None):
    """Format Unix timestamp resume_at into human-readable local time + remaining countdown."""
    try:
        ts = float(resume_at)
    except (TypeError, ValueError):
        return str(resume_at)
    current_ts = now if now is not None else time.time()
    clock = datetime.fromtimestamp(ts).strftime('%H:%M:%S')
    remaining = max(0.0, ts - current_ts)
    if remaining >= 1:
        return f'{clock}（約剩 {format_duration(remaining)}）'
    return f'{clock}（即將恢復）'


def format_period_short(months):
    if months == 0:
        return '全部歷史'
    if months >= 12 and months % 12 == 0:
        return f'{months // 12} 年'
    return f'{months} 個月'


def resolve_emoji_filter(emojis, emoji_idx):
    if emoji_idx == -2:
        return SENTIMENT_POSITIVE, -2
    if emoji_idx == -3:
        return SENTIMENT_NEGATIVE, -3
    if 0 <= emoji_idx < len(emojis):
        return emojis[emoji_idx], emoji_idx
    return '', -1


def format_emoji_filter_label(emoji):
    if emoji == SENTIMENT_POSITIVE:
        return '👍 正評'
    if emoji == SENTIMENT_NEGATIVE:
        return '👎 負評'
    return emoji if emoji else '全部反應'


def format_period_label(result):
    start_month = result.get('start_month') or result.get('month', '')
    end_month = result.get('month', '')
    months = result.get('months', 1)
    if start_month == end_month:
        return f'{end_month}（1 個月）'
    period = format_period_short(months)
    return f'{start_month} ～ {end_month}（{period}）'


def format_progress_text(chat_title, month, months, status_data, now=None):
    period = format_period_short(months)
    status = status_data.get('status', 'queued')
    labels = {
        'queued': '排隊準備中…',
        'reading_cache': '讀取本機快取中…',
        'running': '正在向 Telegram 同步訊息…',
        'waiting': 'Telegram 限流冷卻中，稍後自動繼續…',
        'finalizing': '正在整理排行榜…',
        'done': '查詢完成',
        'cancelled': '查詢已取消',
        'error': '查詢失敗',
    }
    lines = [
        f'⏳ <b>{html.escape(chat_title)}</b>',
        f'📅 截止月份：{html.escape(month)}（{period}）',
        f'狀態：{labels.get(status, status)}',
    ]
    if status == 'waiting' and status_data.get('resume_at'):
        streak = status_data.get('flood_streak')
        streak_note = f'（第 {streak} 次冷卻）' if streak else ''
        lines.append(f"預計恢復：{html.escape(format_resume_at(status_data['resume_at'], now=now))}{streak_note}")
    scanned = status_data.get('scanned', 0)
    reacted = status_data.get('reacted', 0)
    cache_count = status_data.get('cache_count', 0)
    new_count = status_data.get('new', 0)
    checked = status_data.get('checked', 0)
    if scanned or cache_count or new_count or checked:
        lines.append(f'已掃描：{scanned:,} 則｜有反應：{reacted:,} 則')
        detail = []
        if cache_count:
            detail.append(f'快取 {cache_count:,}')
        if new_count:
            detail.append(f'新抓 {new_count:,}')
        if checked:
            detail.append(f'核對 {checked:,}')
        if detail:
            lines.append('明細：' + ' · '.join(detail))
    if status == 'error' and status_data.get('error'):
        lines.append(f"❌ {html.escape(str(status_data['error']))}")
    return '\n'.join(lines)


def format_ranking_message(result, page_data, emoji, page_index, page_size=ITEMS_PER_PAGE, keyword=''):
    """Render a mobile-friendly HTML ranking message safely under Telegram's 4096-char limit."""
    title = html.escape(result['chat']['title'])
    period = html.escape(format_period_label(result))
    emoji_label = html.escape(format_emoji_filter_label(emoji))
    kw = (keyword or '').strip()
    kw_note = f'｜關鍵字：「{html.escape(kw)}」' if kw else ''
    matches = page_data.get('matches', 0)
    messages = page_data.get('messages', [])
    scanned = result.get('scanned', 0)
    reacted = result.get('reacted', 0)

    badge = ''
    if result.get('cached'):
        cm = result.get('cached_months')
        tm = result.get('total_months')
        if cm and tm and cm < tm:
            badge = f'（本機快取 {cm}/{tm} 個月）'
        else:
            badge = '（本機快取）'
    elif not result.get('complete', True):
        badge = '（同步中部分結果）'

    header_lines = [
        f'🏆 <b>{title}</b>{badge}',
        f'📅 {period}｜表情：{emoji_label}{kw_note}',
        f'📊 掃描 {scanned:,} 則｜有反應 {reacted:,} 則',
    ]

    if not messages:
        header_lines.append('')
        header_lines.append('此條件下沒有符合的訊息。')
        return '\n'.join(header_lines)

    start_rank = page_index * page_size + 1
    end_rank = start_rank + len(messages) - 1
    header_lines.append(f'📋 第 {start_rank}–{end_rank} / {matches:,} 名')
    header_lines.append('')

    blocks = ['\n'.join(header_lines)]
    total_len = len(blocks[0])

    for offset_idx, row in enumerate(messages):
        rank = start_rank + offset_idx
        reactions = row.get('reactions') or {}
        score = reactions.get(emoji, 0) if emoji else row.get('total', 0)
        top_rx = sorted(reactions.items(), key=lambda kv: (-kv[1], kv[0]))[:4]
        rx_text = ' · '.join(f'{html.escape(k)} {v}' for k, v in top_rx)
        date_str = html.escape(str(row.get('date', ''))[:10])
        link = row.get('link') or ''
        link_html = f' · <a href="{html.escape(link, quote=True)}">前往原訊息</a>' if link else ''
        snippet = html.escape(truncate_text(row.get('text', ''), 75))

        entry = (
            f'<b>{rank}.</b> 🔥 <b>{score:,}</b>'
            + (f'（{rx_text}）' if rx_text else '')
            + f'\n{date_str}{link_html}\n{snippet}'
        )
        if total_len + len(entry) + 2 > MAX_MESSAGE_LEN:
            blocks.append('…（內容過長已截斷，請翻頁或匯出 CSV）')
            break
        blocks.append(entry)
        total_len += len(entry) + 2

    return '\n\n'.join(blocks)


def format_cross_chat_top_message(
    month, months, data, page_index, page_size=ITEMS_PER_PAGE,
    emoji='', keyword='', sort_mode='hot', scope='all', heading=None,
):
    period = format_period_short(months)
    matches = data.get('matches', 0)
    messages = data.get('messages', [])
    chats_used = data.get('chats_used', 0)
    scanned = data.get('scanned', 0)
    emoji_label = html.escape(format_emoji_filter_label(emoji))
    scope_label = '⭐ 常用群組' if scope == 'favorites' else '全部快取'
    kw = (keyword or '').strip()
    kw_note = f'｜關鍵字：「{html.escape(kw)}」' if kw else ''

    if heading:
        title_line = heading
    elif sort_mode == 'darkhorse':
        title_line = '📈 <b>跨群組黑馬榜</b>（⚖️ 相對群均熱度）'
    else:
        title_line = '🌟 <b>跨群組熱門總榜</b>（🔥 絕對反應數）'

    header_lines = [
        title_line,
        ('' if heading else f'📅 截止 {html.escape(month)}（{period}）｜') + f'{scope_label}（{chats_used} 群）',
        f'🎯 表情：{emoji_label}{kw_note}',
        f'📊 掃描 {scanned:,} 則｜符合 {matches:,} 則',
    ]
    if not messages:
        header_lines.append('')
        header_lines.append('此條件下沒有符合的本機快取訊息。')
        return '\n'.join(header_lines)

    start_rank = page_index * page_size + 1
    end_rank = start_rank + len(messages) - 1
    header_lines.append(f'📋 第 {start_rank}–{end_rank} / {matches:,} 名')
    header_lines.append('')

    blocks = ['\n'.join(header_lines)]
    total_len = len(blocks[0])

    for offset_idx, row in enumerate(messages):
        rank = start_rank + offset_idx
        reactions = row.get('reactions') or {}
        score = row.get('score', row.get('total', 0))
        ratio = row.get('ratio', 1.0)
        top_rx = sorted(reactions.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        rx_text = ' · '.join(f'{html.escape(k)} {v}' for k, v in top_rx)
        date_str = html.escape(str(row.get('date', ''))[:10])
        chat_title = html.escape(truncate_text(row.get('chat_title', ''), 22))
        link = row.get('link') or ''
        link_html = f' · <a href="{html.escape(link, quote=True)}">前往原訊息</a>' if link else ''
        snippet = html.escape(truncate_text(row.get('text', ''), 68))

        score_icon = html.escape(emoji) if emoji else '🔥'
        if sort_mode == 'darkhorse':
            headline = f'<b>{rank}.</b> ⚖️ <b>{ratio:.1f}x 群均</b> · {score_icon} <b>{score:,}</b>'
        else:
            headline = f'<b>{rank}.</b> {score_icon} <b>{score:,}</b>' + (f' · <i>{ratio:.1f}x 群均</i>' if ratio >= 1.5 else '')

        entry = (
            headline
            + (f'（{rx_text}）' if rx_text else '')
            + f'\n【{chat_title}】{date_str}{link_html}\n{snippet}'
        )
        if total_len + len(entry) + 2 > MAX_MESSAGE_LEN:
            blocks.append('…（內容過長已截斷，請翻頁或匯出 CSV）')
            break
        blocks.append(entry)
        total_len += len(entry) + 2

    return '\n\n'.join(blocks)


def build_chat_buttons(chats, page=0, per_page=CHATS_PER_PAGE, favorites=None, cached_map=None):
    fav_set = set(favorites or ())
    cached_map = cached_map or {}
    total = len(chats)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    start = page * per_page
    slice_chats = chats[start : start + per_page]

    rows = []
    for idx, chat in enumerate(slice_chats, start=start):
        star = '⭐ ' if chat['id'] in fav_set else ''
        icon = '📢' if chat.get('kind') == 'channel' else '👥'
        cache_mark = ' ⚡' if chat['id'] in cached_map else ''
        label = chat['title']
        if len(label) > 28:
            label = label[:27] + '…'
        rows.append([Button.inline(f'{star}{icon} {label}{cache_mark}', data=f'c:{idx}'.encode())])

    nav = []
    if page > 0:
        nav.append(Button.inline('◀️ 上一頁', data=f'cp:{page - 1}'.encode()))
    if total_pages > 1:
        nav.append(Button.inline(f'{page + 1} / {total_pages}', data=b'noop'))
    if page + 1 < total_pages:
        nav.append(Button.inline('下一頁 ▶️', data=f'cp:{page + 1}'.encode()))
    if nav:
        rows.append(nav)

    rows.append([Button.inline('🔄 重新整理清單', data=b'cr')])
    return rows


def build_range_buttons(chat_idx, now=None, is_favorite=False, cached_months=None, chat_id='', web_url=''):
    months = recent_months(2, now=now)
    this_month = months[0]
    prev_month = months[1]
    rows = []
    cached_months = cached_months or []
    if cached_months:
        count = len(cached_months)
        rows.append([
            Button.inline(f'⚡ 僅讀快取（秒開，已存 {count} 個月）', data=f'q:{chat_idx}:{this_month}:0'.encode()),
        ])
    bottom_row = [Button.inline('⬅️ 返回群組清單', data=b'back:chats')]
    if web_url:
        deep = build_web_deep_link(web_url, chat_id=chat_id, month=this_month, months=1)
        bottom_row.insert(0, Button.url('🌐 網頁版開啟', deep))
    rows.extend([
        [
            Button.inline(f'本月 ({this_month})', data=f'm:{chat_idx}:{this_month}:1'.encode()),
            Button.inline(f'上月 ({prev_month})', data=f'm:{chat_idx}:{prev_month}:1'.encode()),
        ],
        [
            Button.inline('近 6 個月', data=f'm:{chat_idx}:{this_month}:6'.encode()),
            Button.inline('近 1 年', data=f'm:{chat_idx}:{this_month}:12'.encode()),
        ],
        [
            Button.inline('近 2 年', data=f'm:{chat_idx}:{this_month}:24'.encode()),
            Button.inline('近 3 年', data=f'm:{chat_idx}:{this_month}:36'.encode()),
            Button.inline('♾️ 全部歷史', data=f'm:{chat_idx}:{this_month}:0'.encode()),
        ],
        [
            Button.inline('📅 其他月份', data=f'mp:{chat_idx}'.encode()),
            Button.inline('★ 取消釘選' if is_favorite else '⭐ 釘選常用', data=f'fav:{chat_idx}'.encode()),
        ],
        bottom_row,
    ])
    return rows


def build_month_picker_buttons(chat_idx, now=None):
    months = recent_months(12, now=now)
    rows = []
    for i in range(0, len(months), 3):
        rows.append([
            Button.inline(m, data=f'ms:{chat_idx}:{m}'.encode())
            for m in months[i : i + 3]
        ])
    rows.append([Button.inline('⬅️ 返回', data=f'c:{chat_idx}'.encode())])
    return rows


def build_period_for_month_buttons(chat_idx, month):
    return [
        [
            Button.inline('該月（1 個月）', data=f'm:{chat_idx}:{month}:1'.encode()),
            Button.inline('往前 6 個月', data=f'm:{chat_idx}:{month}:6'.encode()),
            Button.inline('往前 1 年', data=f'm:{chat_idx}:{month}:12'.encode()),
        ],
        [
            Button.inline('往前 2 年', data=f'm:{chat_idx}:{month}:24'.encode()),
            Button.inline('往前 3 年', data=f'm:{chat_idx}:{month}:36'.encode()),
            Button.inline('♾️ 全部歷史', data=f'm:{chat_idx}:{month}:0'.encode()),
        ],
        [
            Button.inline('⚡ 僅讀快取（該月）', data=f'q:{chat_idx}:{month}:1'.encode()),
            Button.inline('🔄 強制重驗舊月', data=f'mf:{chat_idx}:{month}:1'.encode()),
        ],
        [Button.inline('⬅️ 重選月份', data=f'mp:{chat_idx}'.encode())],
    ]


def _build_preview_rows(item_count, page, page_size, item_prefix, close_data):
    """Build compact numbered buttons to preview original media/posts directly in chat."""
    rows = []
    if item_count <= 0:
        rows.append([Button.inline('⬅️ 收合預覽', data=close_data)])
        return rows
    start_rank = page * page_size + 1
    btns = [
        Button.inline(f'👁 {start_rank + idx}', data=f'{item_prefix}:{idx}'.encode())
        for idx in range(item_count)
    ]
    for i in range(0, len(btns), 5):
        rows.append(btns[i : i + 5])
    action_row = []
    if item_count >= 2:
        top_n = min(3, item_count)
        action_row.append(Button.inline(f'⚡ 一次預覽本頁前 {top_n} 名', data=f'{item_prefix}:top3'.encode()))
    action_row.append(Button.inline('⬅️ 收合預覽', data=close_data))
    rows.append(action_row)
    return rows


def build_ranking_buttons(
    job_short, mode, emojis, emoji_idx, page, total_matches, chat_idx,
    page_size=ITEMS_PER_PAGE, keyword='', show_preview=False, shown_count=0, web_deep_link='',
):
    total_pages = max(1, (total_matches + page_size - 1) // page_size)
    rows = []

    nav = []
    if page > 0:
        nav.append(Button.inline('◀️ 上一頁', data=f'v:{job_short}:{mode}:{emoji_idx}:{page - 1}'.encode()))
    nav.append(Button.inline(f'{page + 1} / {total_pages}', data=b'noop'))
    if page + 1 < total_pages:
        nav.append(Button.inline('下一頁 ▶️', data=f'v:{job_short}:{mode}:{emoji_idx}:{page + 1}'.encode()))
    rows.append(nav)

    if show_preview:
        rows.extend(_build_preview_rows(
            shown_count, page, page_size,
            item_prefix=f'pi:{job_short}:{mode}:{emoji_idx}:{page}',
            close_data=f'v:{job_short}:{mode}:{emoji_idx}:{page}'.encode(),
        ))
        return rows

    # Sentiment + Emoji filter row(s): -1 all, -2 positive, -3 negative
    rows.append([
        Button.inline('✓ 全部' if emoji_idx == -1 else '全部', data=f'v:{job_short}:{mode}:-1:0'.encode()),
        Button.inline('✓ 👍 正評' if emoji_idx == -2 else '👍 正評', data=f'v:{job_short}:{mode}:-2:0'.encode()),
        Button.inline('✓ 👎 負評' if emoji_idx == -3 else '👎 負評', data=f'v:{job_short}:{mode}:-3:0'.encode()),
    ])
    filter_buttons = []
    for idx, em in enumerate(emojis[:MAX_EMOJIS_SHOWN]):
        label = f'✓ {em}' if emoji_idx == idx else em
        if len(label) > 12:
            label = label[:11] + '…'
        filter_buttons.append(Button.inline(label, data=f'v:{job_short}:{mode}:{idx}:0'.encode()))

    for i in range(0, len(filter_buttons), 4):
        rows.append(filter_buttons[i : i + 4])

    if mode != 'f':
        rows.append([Button.inline('🔄 切換為完整結果（同步完成後）', data=f'v:{job_short}:f:-1:0'.encode())])

    kw = (keyword or '').strip()
    kw_btn = (
        Button.inline(f'❌ 清除「{truncate_text(kw, 8)}」', data=f'kwc:{job_short}:{mode}:{emoji_idx}'.encode())
        if kw
        else Button.inline('🔍 關鍵字', data=f'kw:{job_short}:{mode}:{emoji_idx}'.encode())
    )
    tool_row = []
    if shown_count > 0:
        tool_row.append(Button.inline('👁 預覽貼文', data=f'pv:{job_short}:{mode}:{emoji_idx}:{page}'.encode()))
    tool_row.extend([
        kw_btn,
        Button.inline('📥 CSV', data=f'csv:{job_short}:{mode}:{emoji_idx}'.encode()),
    ])
    rows.append(tool_row)

    bottom_row = []
    if web_deep_link:
        bottom_row.append(Button.url('🌐 網頁版', web_deep_link))
    bottom_row.extend([
        Button.inline('📅 換時間', data=f'c:{chat_idx}'.encode()),
        Button.inline('📋 換群組', data=b'back:chats'),
    ])
    rows.append(bottom_row)
    return rows


def build_cross_chat_top_buttons(
    month, months, page, total_matches, emojis=None, emoji_idx=-1,
    sort_mode='hot', scope='all', keyword='', show_preview=False, shown_count=0,
    page_size=ITEMS_PER_PAGE, now=None, web_url='',
):
    total_pages = max(1, (total_matches + page_size - 1) // page_size)
    rec = recent_months(2, now=now)
    this_m, prev_m = rec[0], rec[1]
    emojis = emojis or []
    s_code = 'd' if sort_mode == 'darkhorse' else 'h'
    c_code = 'f' if scope == 'favorites' else 'a'
    rows = []

    def cb(m=month, ms=months, ei=emoji_idx, sc=s_code, cc=c_code, pg=page):
        return f't:{m}:{ms}:{ei}:{sc}:{cc}:{pg}'.encode()

    nav = []
    if page > 0:
        nav.append(Button.inline('◀️ 上一頁', data=cb(pg=page - 1)))
    nav.append(Button.inline(f'{page + 1} / {total_pages}', data=b'noop'))
    if page + 1 < total_pages:
        nav.append(Button.inline('下一頁 ▶️', data=cb(pg=page + 1)))
    rows.append(nav)

    if show_preview:
        rows.extend(_build_preview_rows(
            shown_count, page, page_size,
            item_prefix=f'tpi:{month}:{months}:{emoji_idx}:{s_code}:{c_code}:{page}',
            close_data=cb(),
        ))
        return rows

    rows.append([
        Button.inline('✓ 本月' if (month == this_m and months == 1) else '本月', data=cb(m=this_m, ms=1, pg=0)),
        Button.inline('✓ 上月' if (month == prev_m and months == 1) else '上月', data=cb(m=prev_m, ms=1, pg=0)),
        Button.inline('✓ 近 6 月' if (month == this_m and months == 6) else '近 6 月', data=cb(m=this_m, ms=6, pg=0)),
    ])
    rows.append([
        Button.inline('✓ 近 1 年' if (month == this_m and months == 12) else '近 1 年', data=cb(m=this_m, ms=12, pg=0)),
        Button.inline('✓ 近 2 年' if (month == this_m and months == 24) else '近 2 年', data=cb(m=this_m, ms=24, pg=0)),
        Button.inline('✓ 近 3 年' if (month == this_m and months == 36) else '近 3 年', data=cb(m=this_m, ms=36, pg=0)),
        Button.inline('✓ ♾️ 全部' if (month == this_m and months == 0) else '♾️ 全部', data=cb(m=this_m, ms=0, pg=0)),
    ])

    rows.append([
        Button.inline('✓ 🔥 熱門' if s_code == 'h' else '🔥 熱門', data=cb(sc='h', pg=0)),
        Button.inline('✓ ⚖️ 黑馬' if s_code == 'd' else '⚖️ 黑馬', data=cb(sc='d', pg=0)),
        Button.inline('✓ 🌐 全部' if c_code == 'a' else '🌐 全部', data=cb(cc='a', pg=0)),
        Button.inline('✓ ⭐ 常用' if c_code == 'f' else '⭐ 常用', data=cb(cc='f', pg=0)),
    ])

    rows.append([
        Button.inline('✓ 全部' if emoji_idx == -1 else '全部', data=cb(ei=-1, pg=0)),
        Button.inline('✓ 👍 正評' if emoji_idx == -2 else '👍 正評', data=cb(ei=-2, pg=0)),
        Button.inline('✓ 👎 負評' if emoji_idx == -3 else '👎 負評', data=cb(ei=-3, pg=0)),
    ])
    filter_buttons = []
    for idx, em in enumerate(emojis[:MAX_EMOJIS_SHOWN]):
        label = f'✓ {em}' if emoji_idx == idx else em
        if len(label) > 12:
            label = label[:11] + '…'
        filter_buttons.append(Button.inline(label, data=cb(ei=idx, pg=0)))
    for i in range(0, len(filter_buttons), 4):
        rows.append(filter_buttons[i : i + 4])

    kw = (keyword or '').strip()
    kw_btn = (
        Button.inline(f'❌ 清除「{truncate_text(kw, 8)}」', data=f'tkc:{month}:{months}:{emoji_idx}:{s_code}:{c_code}'.encode())
        if kw
        else Button.inline('🔍 關鍵字', data=f'tkw:{month}:{months}:{emoji_idx}:{s_code}:{c_code}'.encode())
    )
    tool_row = []
    if shown_count > 0:
        tool_row.append(Button.inline('👁 預覽貼文', data=f'tpv:{month}:{months}:{emoji_idx}:{s_code}:{c_code}:{page}'.encode()))
    tool_row.extend([
        kw_btn,
        Button.inline('📥 CSV', data=f'tcsv:{month}:{months}:{emoji_idx}:{s_code}:{c_code}'.encode()),
    ])
    rows.append(tool_row)
    bottom_row = []
    if web_url:
        bottom_row.append(Button.url('🌐 網頁版', web_url))
    bottom_row.append(Button.inline('📋 單一群組排行', data=b'back:chats'))
    rows.append(bottom_row)
    return rows


def recent_buttons():
    return [[Button.inline('🔥 近 24 小時', data=b'cmd:today'), Button.inline('📆 近 7 天', data=b'cmd:week')]]


class UserState:
    def __init__(self):
        self.all_chats = []
        self.filtered_chats = []
        self.query = ''
        self.chat_page = 0
        self.jobs = {}  # short_id -> dict
        self.active_job_short = None
        self.active_watcher = None
        self.pending_keyword = None
        self.top_keyword = ''
        self.top_emojis = []
        self.last_top_messages = []

    def register_job(self, job_id, chat_idx, chat_title, month='', months=1):
        short_id = job_id[:8]
        self.jobs[short_id] = {
            'job_id': job_id,
            'chat_idx': chat_idx,
            'chat_title': chat_title,
            'month': month,
            'months': months,
            'emojis': [],
            'keyword': '',
            'viewing_preview': False,
        }
        while len(self.jobs) > 6:
            oldest = next(iter(self.jobs))
            self.jobs.pop(oldest, None)
        return short_id


class ReactionRankingBot:
    def __init__(
        self, rankings, bot_client, allowed_user_ids=None, data_dir=None, bot_username=None,
        web_url='', web_dns_url='',
    ):
        self.rankings = rankings
        self.bot = bot_client
        self.bot_username = bot_username
        self.web_url = web_url
        self.web_dns_url = web_dns_url
        self.allowed_user_ids = set(allowed_user_ids or ())
        self.data_dir = Path(data_dir) if data_dir else getattr(rankings, 'data_dir', ROOT)
        prefs = load_prefs(self.data_dir)
        self.favorites = prefs['favorites']
        self.watched_chats = prefs['watched_chats']
        self.auto_sync = prefs['auto_sync']
        self.digest = prefs['digest']
        self.autosync_running = False
        self.autosync_task = None
        self.idle_cache_running = False
        self.idle_job_id = None
        self.idle_last_finished = 0.0
        self.last_user_activity = time.monotonic()
        self.suppress_forward_until = 0.0
        self.states = {}  # user_id -> UserState

    def _save_prefs(self):
        save_prefs(self.data_dir, {
            'favorites': self.favorites,
            'watched_chats': self.watched_chats,
            'auto_sync': self.auto_sync,
            'digest': self.digest,
        })

    def _watched_map(self):
        return {str(w['id']): w for w in self.watched_chats if w.get('id')}

    def _merge_watched(self, chats):
        existing = {c['id'] for c in chats}
        merged = list(chats)
        for w in self.watched_chats:
            cid = str(w['id'])
            if cid not in existing:
                merged.append({
                    'id': cid,
                    'title': w.get('title') or f"@{w.get('username', cid)}",
                    'kind': w.get('kind', 'channel'),
                    'username': w.get('username', ''),
                    'watched': True,
                })
                existing.add(cid)
        return merged

    async def _run_backend(self, coro):
        return await asyncio.wrap_future(self.rankings.submit(coro))

    def _is_backend_busy(self):
        fn = getattr(self.rankings, 'is_busy', None)
        return bool(fn()) if callable(fn) else False

    def _cached_details(self):
        fn = getattr(self.rankings, 'cached_chat_details', None)
        if callable(fn):
            return fn()
        fn_m = getattr(self.rankings, 'cached_chat_months', None)
        if callable(fn_m):
            return {cid: {'months': months, 'bytes': 0} for cid, months in fn_m().items()}
        return {}

    def _cached_map(self):
        return {cid: info['months'] for cid, info in self._cached_details().items()}

    async def ensure_owner_allowed(self):
        """If no explicit whitelist is set, lock the bot to the logged-in Telegram account."""
        if not self.allowed_user_ids:
            await self._run_backend(self.rankings.connect())
            if self.rankings.account_id is None:
                await self._run_backend(self.rankings.load_dialogs())
            if self.rankings.account_id:
                self.allowed_user_ids.add(int(self.rankings.account_id))
                log.info('未設定 ALLOWED_USER_IDS，已自動鎖定僅允許本機登入帳號 ID：%s', self.rankings.account_id)

    def is_allowed(self, user_id):
        return user_id is not None and int(user_id) in self.allowed_user_ids

    def state_for(self, user_id):
        if user_id not in self.states:
            self.states[user_id] = UserState()
        return self.states[user_id]

    async def load_chats(self, state, force=False):
        used_cache_fallback = False
        cached_map = self._cached_map()
        if not force and state.all_chats:
            state.all_chats = self._merge_watched(state.all_chats)
            state.filtered_chats = filter_chats(state.all_chats, state.query, self.favorites, cached_map=cached_map)
            return state.filtered_chats, False

        if self._is_backend_busy():
            cached = state.all_chats or load_dialogs_cache(self.data_dir)
            if cached:
                state.all_chats = self._merge_watched(cached)
                state.filtered_chats = filter_chats(state.all_chats, state.query, self.favorites, cached_map=cached_map)
                return state.filtered_chats, True

        if not force and not state.all_chats:
            disk_cached = load_dialogs_cache(self.data_dir)
            if disk_cached and self._is_backend_busy():
                state.all_chats = self._merge_watched(disk_cached)
                state.filtered_chats = filter_chats(state.all_chats, state.query, self.favorites, cached_map=cached_map)
                return state.filtered_chats, True

        dialogs = await self._run_backend(self.rankings.load_dialogs())
        save_dialogs_cache(self.data_dir, dialogs)
        state.all_chats = self._merge_watched(dialogs)
        cached_map = self._cached_map()
        state.filtered_chats = filter_chats(state.all_chats, state.query, self.favorites, cached_map=cached_map)
        return state.filtered_chats, used_cache_fallback

    def _account_id(self):
        fn = getattr(self.rankings, 'resolve_cached_account_id', None)
        if callable(fn):
            return fn()
        return getattr(self.rankings, 'account_id', None)

    def _cooldown_snapshot(self):
        aid = self._account_id()
        cache_dir = getattr(self.rankings, 'cache_dir', None)
        if not aid or not cache_dir:
            return None
        cd_path = Path(cache_dir) / str(int(aid)) / 'flood-cooldown.json'
        if not cd_path.is_file():
            return None
        cd = FloodCooldown(cd_path)
        rem = cd.remaining()
        if rem <= 0:
            return None
        return {'until': cd.until, 'remaining': rem, 'streak': cd.streak}

    def _autosync_target_ids(self):
        cached_ids = sorted(self._cached_map().keys(), key=lambda cid: -len(self._cached_map()[cid]))
        watched_ids = [str(w['id']) for w in self.watched_chats if w.get('id')]
        ordered = []
        for cid in list(self.favorites) + watched_ids + cached_ids:
            if cid not in ordered:
                ordered.append(cid)
            if len(ordered) >= AUTOSYNC_MAX_CHATS:
                break
        return ordered

    def build_watch_message(self):
        lines = [
            '👀 <b>未訂閱公開頻道追蹤清單</b>',
            '加入清單後不需訂閱頻道，即可查詢排行榜並由背景自動慢慢快取歷史月份。',
            '',
        ]
        if not self.watched_chats:
            lines.append('（目前清單為空）')
        else:
            cached_map = self._cached_map()
            for idx, w in enumerate(self.watched_chats, 1):
                cid = str(w['id'])
                cnt = len(cached_map.get(cid, []))
                title = html.escape(w.get('title') or w.get('username') or cid)
                uname = html.escape(w.get('username', ''))
                lines.append(f'{idx}. <b>{title}</b> (@{uname}) · 已快取 {cnt} 個月')
        lines.append('\n新增方式：傳送 <code>/watch @頻道帳號</code> 或 <code>/watch https://t.me/頻道帳號</code>')
        lines.append('移除方式：傳送 <code>/unwatch @頻道帳號</code>')
        buttons = [
            [Button.inline('▶️ 立即背景緩存', data=b'as:now')],
            [Button.inline('📋 瀏覽群組／頻道', data=b'back:chats')],
        ]
        return '\n'.join(lines), buttons

    def build_autosync_message(self):
        cfg = self.auto_sync
        enabled = cfg.get('enabled', True)
        idle_enabled = cfg.get('idle_cache', True)
        hour = int(cfg.get('hour', 4))
        minute = int(cfg.get('minute', 0))
        targets = self._autosync_target_ids()
        current_month = recent_months(1)[0]
        cached_map = self._cached_map()
        known_dialogs = getattr(self.rankings, 'dialogs', None) or {}
        total_chats = len(known_dialogs) or len(load_dialogs_cache(self.data_dir))
        covered = sum(1 for cid, ms in cached_map.items() if current_month in ms)
        lines = [
            '🌙 <b>背景自動快取與排程</b>',
            f"閒置慢速快取：{'✅ 已開啟' if idle_enabled else '⏸ 已關閉'}" + ('（正在背景緩存中…）' if self.idle_cache_running else ''),
            '閒置規則：無人操作 3 分鐘後，每 1.5 分鐘自動慢速快取 1 個群組／頻道（近 1 個月），手動查詢時會立即讓道。',
            f'本月覆蓋進度：已快取 <b>{covered}</b>' + (f' / {total_chats} 個群組與頻道' if total_chats else ' 個群組與頻道'),
        ]
        if cfg.get('idle_last_chat'):
            ts = (cfg.get('idle_last_at') or '')[:19].replace('T', ' ')
            lines.append(f"最近閒置快取：{html.escape(cfg['idle_last_chat'])}（{html.escape(ts)}）")
        lines.extend([
            '',
            f"每日定時預抓：{'✅ 已開啟' if enabled else '⏸ 已關閉'}" + ('（正在背景執行中…）' if self.autosync_running else ''),
            f'每日時間：<b>{hour:02d}:{minute:02d}</b>（預抓對象：⭐ 常用 + ⚡ 已快取共 {len(targets)} 個）',
        ])
        if cfg.get('last_run'):
            lines.append(f"上次排程：{html.escape(cfg['last_run'][:19].replace('T', ' '))}")
        if cfg.get('last_summary'):
            lines.append(f"上次結果：{html.escape(cfg['last_summary'])}")

        buttons = [
            [
                Button.inline('⏸ 關閉閒置慢速快取' if idle_enabled else '✅ 開啟閒置慢速快取', data=b'as:idle'),
            ],
            [
                Button.inline('⏸ 關閉每日排程' if enabled else '✅ 開啟每日排程', data=b'as:toggle'),
                Button.inline('▶️ 立即預抓本月', data=b'as:now'),
            ],
            [
                Button.inline('✓ 03:00' if hour == 3 else '03:00', data=b'as:time:3'),
                Button.inline('✓ 04:00' if hour == 4 else '04:00', data=b'as:time:4'),
                Button.inline('✓ 06:00' if hour == 6 else '06:00', data=b'as:time:6'),
            ],
            [Button.inline('📋 瀏覽群組／頻道', data=b'back:chats')],
        ]
        return '\n'.join(lines), buttons

    def build_digest_settings_message(self):
        cfg = self.digest
        enabled = cfg.get('enabled', True)
        freq = cfg.get('frequency', 'weekly')
        hour = int(cfg.get('hour', 21))
        minute = int(cfg.get('minute', 0))
        mode = cfg.get('mode', 'hot')
        scope = cfg.get('scope', 'all')

        freq_label = f'每週日 {hour:02d}:{minute:02d}' if freq == 'weekly' else f'每天 {hour:02d}:{minute:02d}'
        mode_label = '⚖️ 黑馬相對熱度' if mode == 'darkhorse' else '🔥 熱門反應數'
        scope_label = '⭐ 僅釘選常用群組' if scope == 'favorites' else '🌐 全部已快取群組'

        lines = [
            '📬 <b>自動精華懶人包推播</b>',
            f"狀態：{'✅ 已開啟' if enabled else '⏸ 已關閉'}",
            f'推播頻率：<b>{freq_label}</b>',
            f'排序方式：{mode_label}',
            f'統計範圍：{scope_label}',
        ]
        if cfg.get('last_sent'):
            lines.append(f"上次推播：{html.escape(cfg['last_sent'][:19].replace('T', ' '))}")

        buttons = [
            [
                Button.inline('⏸ 關閉推播' if enabled else '✅ 開啟推播', data=b'dg:toggle'),
                Button.inline('📨 立即發送一期試看', data=b'dg:now'),
            ],
            [
                Button.inline('✓ 每週日' if freq == 'weekly' else '每週日', data=b'dg:freq:weekly'),
                Button.inline('✓ 每天' if freq == 'daily' else '每天', data=b'dg:freq:daily'),
                Button.inline('✓ 09:00' if hour == 9 else '09:00', data=b'dg:hour:9'),
                Button.inline('✓ 21:00' if hour == 21 else '21:00', data=b'dg:hour:21'),
            ],
            [
                Button.inline('✓ 🔥 熱門' if mode == 'hot' else '🔥 熱門', data=b'dg:mode:hot'),
                Button.inline('✓ ⚖️ 黑馬' if mode == 'darkhorse' else '⚖️ 黑馬', data=b'dg:mode:darkhorse'),
                Button.inline('✓ 🌐 全部' if scope == 'all' else '🌐 全部', data=b'dg:scope:all'),
                Button.inline('✓ ⭐ 常用' if scope == 'favorites' else '⭐ 常用', data=b'dg:scope:favorites'),
            ],
            [Button.inline('📋 瀏覽群組／頻道', data=b'back:chats')],
        ]
        return '\n'.join(lines), buttons

    async def run_autosync_once(self, notify_chat_id=None, silent=True, suppress_notify=False):
        if self.autosync_running:
            return '背景預抓已在執行中。'
        if self._is_backend_busy():
            return '目前有手動查詢正在進行，略過本次自動預抓。'

        self.autosync_running = True
        try:
            targets = self._autosync_target_ids()
            if not targets:
                summary = '尚無常用或已快取群組，略過。'
                self.auto_sync['last_run'] = datetime.now().astimezone().isoformat()
                self.auto_sync['last_summary'] = summary
                self._save_prefs()
                return summary

            if not getattr(self.rankings, 'dialogs', None):
                chats = await self._run_backend(self.rankings.load_dialogs())
                save_dialogs_cache(self.data_dir, chats)

            current_month = recent_months(1)[0]
            updated_chats = 0
            total_new = 0
            total_changed = 0
            skipped = 0
            watched_map = self._watched_map()
            cached_map = self._cached_map()

            for cid in targets:
                chat_meta = watched_map.get(cid)
                if cid not in getattr(self.rankings, 'dialogs', {}) and not chat_meta:
                    skipped += 1
                    continue
                try:
                    # Sync current month first, plus gently backfill 1 older month if already cached
                    months_to_sync = [current_month]
                    existing_months = sorted(cached_map.get(cid, []))
                    if existing_months:
                        oldest_y, oldest_m = map(int, existing_months[0].split('-'))
                        prev_m = oldest_m - 1
                        prev_y = oldest_y
                        if prev_m == 0:
                            prev_m = 12
                            prev_y -= 1
                        if prev_y >= 2015:
                            months_to_sync.append(f'{prev_y:04d}-{prev_m:02d}')
                    chat_ok = False
                    for target_month in months_to_sync:
                        started = await self._run_backend(
                            self.rankings.start_job(cid, target_month, 1, refresh_closed=False, chat_meta=chat_meta)
                        )
                        job_id = started['id']
                        while True:
                            st = await self._run_backend(self.rankings.job_status(job_id))
                            if st.get('status') in ('done', 'cancelled', 'error'):
                                if st.get('status') == 'done':
                                    chat_ok = True
                                    total_new += int(st.get('new', 0))
                                    total_changed += int(st.get('changed', 0))
                                break
                            await asyncio.sleep(2.0)
                    if chat_ok:
                        updated_chats += 1
                except Exception:
                    log.exception('Auto-sync failed for chat %s', cid)
                    skipped += 1
                await asyncio.sleep(5.0)

            summary = f'已更新 {updated_chats} 個群組（新增 {total_new:,} 則 · 異動 {total_changed:,} 則'
            if skipped:
                summary += f' · 略過 {skipped}'
            summary += '）'
            self.auto_sync['last_run'] = datetime.now().astimezone().isoformat()
            self.auto_sync['last_summary'] = summary
            self._save_prefs()

            if not suppress_notify:
                target_notify = notify_chat_id
                if target_notify is None and self.allowed_user_ids and (total_new > 0 or total_changed > 0):
                    target_notify = next(iter(sorted(self.allowed_user_ids)))
                if self.bot is not None and target_notify is not None:
                    await self.bot.send_message(
                        target_notify,
                        f'🌙 <b>背景自動預抓完成</b>\n{html.escape(summary)}',
                        parse_mode='html',
                        silent=silent,
                    )
            return summary
        finally:
            self.autosync_running = False

    def _collect_chat_stores(self, state, month, months, scope='all', since=None):
        aid = self._account_id()
        cache_dir = getattr(self.rankings, 'cache_dir', None)
        if not aid or not cache_dir:
            return []
        start, end = month_bounds(month, months)
        if since is not None:
            start, _ = month_bounds(since.astimezone().strftime('%Y-%m'))
        segments = list(month_segments(start, end)) if start is not None else None

        known_chats = (state.all_chats if state else []) or load_dialogs_cache(self.data_dir)
        title_map = {c['id']: c['title'] for c in known_chats}
        for w in self.watched_chats:
            title_map.setdefault(str(w['id']), w.get('title') or f"@{w.get('username', w['id'])}")
        details = self._cached_details()
        fav_set = set(self.favorites)
        use_fav_only = scope == 'favorites' and bool(fav_set)

        chat_stores = []
        for cid in details:
            if use_fav_only and cid not in fav_set:
                continue
            paths = []
            if segments is None:
                chat_dir = cache_dir / str(aid) / str(cid)
                if chat_dir.is_dir():
                    for p in sorted(chat_dir.glob('*.sqlite3')):
                        meta = load_metadata(p)
                        if meta and meta['start'] < end.isoformat():
                            paths.append(p)
            else:
                for a, b in segments:
                    p = cache_path(cache_dir, aid, cid, a, b)
                    if valid_metadata(p, a, b):
                        paths.append(p)
            if paths:
                chat_stores.append((cid, title_map.get(cid, cid), paths))
        return chat_stores

    async def build_digest_report(self, now=None, *, quick=None, keyword=''):
        now_dt = (now or datetime.now()).astimezone()
        freq = quick or self.digest.get('frequency', 'weekly')
        mode = 'hot' if quick else self.digest.get('mode', 'hot')
        scope = 'all' if quick else self.digest.get('scope', 'all')
        this_month = now_dt.strftime('%Y-%m')
        hours = 168 if freq == 'weekly' else 24
        utc_now = now_dt.astimezone(timezone.utc)
        fallback = not quick and hours == 24
        since = utc_now - timedelta(hours=48 if fallback else hours)
        chat_stores = await asyncio.to_thread(
            self._collect_chat_stores, None, this_month, 1, scope=scope, since=since
        )

        async def query(window):
            cutoff = (utc_now - timedelta(hours=window)).isoformat()
            return await asyncio.to_thread(
                cross_chat_top, chat_stores, 0, ITEMS_PER_PAGE, keyword, '', mode, cutoff
            )

        data = await query(hours)
        label_window = '近 7 天' if hours == 168 else '近 24 小時'
        if fallback and data['matches'] == 0 and chat_stores:
            data = await query(48)
            label_window = '近 48 小時'

        heading = f"📬 <b>{'本週' if freq == 'weekly' else '今日'}跨頻道精華 Top {ITEMS_PER_PAGE}</b>（{label_window}）"
        if quick:
            heading = f'🔥 <b>{label_window}跨群組熱門榜 Top {ITEMS_PER_PAGE}</b>'
        text = format_cross_chat_top_message(
            this_month, 1, data, 0, page_size=ITEMS_PER_PAGE,
            sort_mode=mode, scope=scope, keyword=keyword, heading=heading,
        )
        if quick:
            if keyword:
                return text, None
            other = recent_buttons()[0][1 if quick == 'daily' else 0]
            return text, [[other]]
        s_code = 'd' if mode == 'darkhorse' else 'h'
        c_code = 'f' if scope == 'favorites' else 'a'
        buttons = [[
            Button.inline('🌟 打開完整跨群組總榜', data=f't:{this_month}:1:-1:{s_code}:{c_code}:0'.encode()),
            Button.inline('⚙️ 推播設定', data=b'cmd:digest'),
        ]]
        return text, buttons

    async def send_digest_now(self, dest_chat_id=None, silent=False, sync_first=False):
        target = dest_chat_id
        if target is None and self.allowed_user_ids:
            target = next(iter(sorted(self.allowed_user_ids)))
        if target is None or self.bot is None:
            return
        if sync_first and not self._is_backend_busy() and not self.autosync_running:
            await self.run_autosync_once(silent=True, suppress_notify=True)
        text, buttons = await self.build_digest_report()
        await self.bot.send_message(target, text, parse_mode='html', buttons=buttons, link_preview=False, silent=silent)
        if dest_chat_id is None:
            self.digest['last_sent'] = datetime.now().astimezone().isoformat()
            self._save_prefs()

    async def _pick_next_idle_chat(self, current_month):
        """Pick one chat (from all joined dialogs + watched) to gently cache for current_month."""
        dialogs = getattr(self.rankings, 'dialogs', None)
        if not dialogs:
            chats = await self._run_backend(self.rankings.load_dialogs())
            save_dialogs_cache(self.data_dir, chats)
            dialogs = getattr(self.rankings, 'dialogs', None) or {}

        watched_map = self._watched_map()
        all_ids = []
        seen = set()
        for cid in list(self.favorites) + list(dialogs.keys()) + list(watched_map.keys()):
            s = str(cid)
            if s not in seen and (s in dialogs or s in watched_map):
                all_ids.append(s)
                seen.add(s)

        if not all_ids:
            return None, None, None

        aid = self._account_id()
        cache_dir = getattr(self.rankings, 'cache_dir', None)
        start, end = month_bounds(current_month, 1)
        now_utc = datetime.now(timezone.utc)
        refresh_cutoff = now_utc - timedelta(hours=IDLE_REFRESH_HOURS)

        stale_candidates = []
        for cid in all_ids:
            dialog = dialogs.get(cid)
            meta_info = watched_map.get(cid)
            title = dialog.name if dialog is not None else (meta_info.get('title') or cid)
            if aid and cache_dir:
                p = cache_path(cache_dir, aid, cid, start, end)
                cmeta = valid_metadata(p, start, end)
                if not cmeta:
                    return cid, title, meta_info
                try:
                    synced_at = datetime.fromisoformat(cmeta['synced_at']).astimezone(timezone.utc)
                except (ValueError, KeyError):
                    return cid, title, meta_info
                if synced_at < refresh_cutoff:
                    stale_candidates.append((synced_at, cid, title, meta_info))
            else:
                return cid, title, meta_info

        if stale_candidates:
            stale_candidates.sort(key=lambda item: item[0])
            _, cid, title, meta_info = stale_candidates[0]
            return cid, title, meta_info
        return None, None, None

    async def run_idle_cache_step(self):
        """When the bot is idle, gently cache 1 chat's current month (1 month window) in the background."""
        if not self.auto_sync.get('idle_cache', True):
            return False
        if self.autosync_running or self.idle_cache_running or self._is_backend_busy():
            return False
        if self._cooldown_snapshot() is not None:
            return False
        now_mono = time.monotonic()
        if now_mono - self.last_user_activity < IDLE_CACHE_DELAY_SECONDS:
            return False
        if self.idle_last_finished and (now_mono - self.idle_last_finished < IDLE_CACHE_INTERVAL_SECONDS):
            return False

        self.idle_cache_running = True
        try:
            current_month = recent_months(1)[0]
            cid, title, chat_meta = await self._pick_next_idle_chat(current_month)
            if not cid:
                self.idle_last_finished = time.monotonic()
                return False
            log.info('閒置背景慢速快取：%s (%s, %s)', title, cid, current_month)
            started = await self._run_backend(
                self.rankings.start_job(cid, current_month, 1, refresh_closed=False, chat_meta=chat_meta)
            )
            job_id = started['id']
            self.idle_job_id = job_id
            while True:
                st = await self._run_backend(self.rankings.job_status(job_id))
                if st.get('status') in ('done', 'cancelled', 'error'):
                    if st.get('status') == 'done':
                        self.auto_sync['idle_last_chat'] = title
                        self.auto_sync['idle_last_at'] = datetime.now().astimezone().isoformat()
                        self._save_prefs()
                        log.info('閒置背景快取完成：%s（新增 %s · 異動 %s）', title, st.get('new', 0), st.get('changed', 0))
                    break
                await asyncio.sleep(2.0)
            return True
        except Exception:
            log.exception('Idle background cache step failed')
            return False
        finally:
            self.idle_job_id = None
            self.idle_cache_running = False
            self.idle_last_finished = time.monotonic()

    async def autosync_scheduler_loop(self):
        """Background loop for idle gradual caching, daily auto-sync, and scheduled digest push."""
        while True:
            try:
                await asyncio.sleep(30)
                now = datetime.now().astimezone()
                today = now.strftime('%Y-%m-%d')

                if self.auto_sync.get('enabled', True) and not self.autosync_running:
                    target_h = int(self.auto_sync.get('hour', 4))
                    target_m = int(self.auto_sync.get('minute', 0))
                    last_run = self.auto_sync.get('last_run', '')
                    if now.hour == target_h and now.minute >= target_m and not last_run.startswith(today):
                        log.info('排程觸發每日自動預抓（%02d:%02d）', target_h, target_m)
                        await self.run_autosync_once(silent=True)

                if self.digest.get('enabled', True):
                    dg_h = int(self.digest.get('hour', 21))
                    dg_m = int(self.digest.get('minute', 0))
                    freq = self.digest.get('frequency', 'weekly')
                    weekday_ok = (freq == 'daily') or (now.weekday() == int(self.digest.get('weekday', 6)))
                    last_sent = self.digest.get('last_sent', '')
                    if weekday_ok and now.hour == dg_h and now.minute >= dg_m and not last_sent.startswith(today):
                        log.info('排程觸發精華懶人包推播（%s %02d:%02d）', freq, dg_h, dg_m)
                        await self.send_digest_now(silent=False, sync_first=True)

                await self.run_idle_cache_step()
            except asyncio.CancelledError:
                return
            except Exception:
                log.exception('Background scheduler error')

    async def _forward_or_copy_from_user(self, source_chat_id, message_id):
        """Run on rankings.loop: cloud-forward original post to bot chat, or fallback download for protected chats."""
        await self.rankings.connect()
        client = self.rankings.client
        dialog = self.rankings.dialogs.get(str(source_chat_id))
        entity = dialog.entity if dialog is not None else await client.get_input_entity(int(source_chat_id))

        if self.bot_username:
            try:
                await client.forward_messages(self.bot_username, int(message_id), from_peer=entity)
                return {'forwarded': True}
            except ChatForwardsRestrictedError:
                pass
            except Exception:
                log.info('Direct forward fallback triggered for chat %s msg %s', source_chat_id, message_id)

        msg = await client.get_messages(entity, ids=int(message_id))
        if msg is None:
            return {'error': '找不到原訊息（可能已被刪除）。'}

        full_text = msg.text or ''
        if msg.photo:
            raw = await client.download_media(msg, file=bytes)
            return {'forwarded': False, 'media_bytes': raw, 'filename': f'post_{message_id}.jpg', 'text': full_text}

        file_obj = getattr(msg, 'file', None)
        size = getattr(file_obj, 'size', 0) or 0
        ext = getattr(file_obj, 'ext', '') or '.bin'
        if file_obj and 0 < size <= PREVIEW_MAX_BYTES:
            raw = await client.download_media(msg, file=bytes)
            return {'forwarded': False, 'media_bytes': raw, 'filename': f'post_{message_id}{ext}', 'text': full_text}
        if file_obj and size > PREVIEW_MAX_BYTES:
            thumb = await client.download_media(msg, file=bytes, thumb=-1)
            note = f'\n\n📦 媒體大小 {format_bytes(size)}（此來源限制轉傳，已擷取預覽縮圖與完整內文）'
            return {
                'forwarded': False,
                'media_bytes': thumb,
                'filename': f'thumb_{message_id}.jpg',
                'text': (full_text + note).strip(),
            }
        return {'forwarded': False, 'text': full_text or '（無文字與可擷取媒體）'}

    async def preview_ranked_item(self, dest_chat_id, source_chat_id, chat_title, row, rank_num):
        msg_id = row['id']
        score = row.get('score', row.get('total', 0))
        link = row.get('link') or ''
        link_part = f' · <a href="{html.escape(link, quote=True)}">前往原訊息</a>' if link else ''
        header = f'👁 <b>第 {rank_num} 名預覽</b>｜【{html.escape(truncate_text(chat_title, 22))}】🔥 <b>{score:,}</b>{link_part}'
        await self.bot.send_message(dest_chat_id, header, parse_mode='html', link_preview=False)

        self.suppress_forward_until = time.monotonic() + 8.0
        outcome = await self._run_backend(self._forward_or_copy_from_user(source_chat_id, msg_id))
        if outcome.get('error'):
            await self.bot.send_message(dest_chat_id, f"⚠️ {outcome['error']}")
            return
        if outcome.get('forwarded'):
            return

        caption = outcome.get('text') or ''
        if len(caption) > 1000:
            caption = caption[:999] + '…'
        media_bytes = outcome.get('media_bytes')
        if media_bytes:
            buf = io.BytesIO(media_bytes)
            buf.name = outcome.get('filename', f'post_{msg_id}.jpg')
            await self.bot.send_file(dest_chat_id, buf, caption=caption or None)
        else:
            body = outcome.get('text') or '（無文字內容）'
            if len(body) > MAX_MESSAGE_LEN:
                body = body[: MAX_MESSAGE_LEN - 1] + '…'
            await self.bot.send_message(dest_chat_id, body, link_preview=False)

    async def build_cache_overview(self, state):
        details = self._cached_details()
        if not details:
            return (
                '💾 <b>本機快取總覽</b>\n\n目前尚未快取任何群組，請先用 /rank 查詢並建立快取。',
                [[Button.inline('🔍 瀏覽群組／頻道', data=b'back:chats')]],
            )

        known_chats = state.all_chats or load_dialogs_cache(self.data_dir)
        title_map = {c['id']: c['title'] for c in known_chats}
        sorted_items = sorted(details.items(), key=lambda kv: (-len(kv[1]['months']), -kv[1]['bytes']))

        total_months = sum(len(v['months']) for _, v in sorted_items)
        total_bytes = sum(v['bytes'] for _, v in sorted_items)
        lines = [
            '💾 <b>本機快取總覽</b>',
            f'共 {len(sorted_items)} 個群組／頻道｜{total_months} 個月份｜佔用 {format_bytes(total_bytes)}',
            '',
        ]
        buttons = []
        for cid, info in sorted_items[:12]:
            title = title_map.get(cid, cid)
            months = info['months']
            span = months[0] if len(months) == 1 else f'{months[0]} ～ {months[-1]}'
            lines.append(f"• <b>{html.escape(title)}</b>：{len(months)} 個月（{span}，{format_bytes(info['bytes'])}）")
            btn_label = title if len(title) <= 24 else title[:23] + '…'
            buttons.append([Button.inline(f'⚡ 秒開 {btn_label}', data=f'cc:{cid}'.encode())])

        this_m = recent_months(1)[0]
        buttons.append([
            Button.inline('🌟 跨群組熱門總榜', data=f't:{this_m}:1:-1:h:a:0'.encode()),
            Button.inline('📋 全部群組', data=b'back:chats'),
        ])
        return '\n'.join(lines), buttons

    async def build_cross_chat_top(
        self, state, month, months, page, emoji_idx=-1, sort_mode='hot', scope='all', show_preview=False
    ):
        aid = self._account_id()
        cache_dir = getattr(self.rankings, 'cache_dir', None)
        if not aid:
            await self._run_backend(self.rankings.connect())
            aid = self._account_id()
        if not aid or not cache_dir:
            return (
                '🌟 <b>跨群組熱門總榜</b>\n\n尚無本機快取資料，請先用 /rank 同步群組。',
                [[Button.inline('📋 瀏覽群組', data=b'back:chats')]],
            )

        chat_stores = self._collect_chat_stores(state, month, months, scope=scope)
        keyword = state.top_keyword

        # Reuse the unfiltered page when no emoji is selected.
        base_data = await asyncio.to_thread(
            cross_chat_top, chat_stores, page * ITEMS_PER_PAGE, ITEMS_PER_PAGE, keyword, '', sort_mode
        )
        emojis = base_data.get('emojis', [])
        state.top_emojis = emojis
        emoji, emoji_idx = resolve_emoji_filter(emojis, emoji_idx)
        if not emoji:
            emoji_idx = -1
            data = base_data
        else:
            data = await asyncio.to_thread(
                cross_chat_top, chat_stores, page * ITEMS_PER_PAGE, ITEMS_PER_PAGE, keyword, emoji, sort_mode
            )
        state.last_top_messages = data['messages']
        text = format_cross_chat_top_message(
            month, months, data, page, page_size=ITEMS_PER_PAGE,
            emoji=emoji, keyword=keyword, sort_mode=sort_mode, scope=scope,
        )
        buttons = build_cross_chat_top_buttons(
            month, months, page, data['matches'],
            emojis=emojis, emoji_idx=emoji_idx, sort_mode=sort_mode, scope=scope,
            keyword=keyword, show_preview=show_preview, shown_count=len(data['messages']),
            page_size=ITEMS_PER_PAGE, web_url=self.web_url,
        )
        return text, buttons

    def build_web_message(self):
        if not self.web_url:
            return (
                '🌐 <b>Tailscale 網頁版</b>\n\n目前未偵測到 Tailscale 內網位址（僅本機執行或已停用網頁埠）。',
                [[Button.inline('📋 瀏覽群組／頻道', data=b'back:chats')]],
            )
        lines = [
            '🌐 <b>Tailscale 完整網頁版</b>（Bot + Web 雙棲共用快取）',
            '',
            f'• 直連網址：<a href="{html.escape(self.web_url, quote=True)}">{html.escape(self.web_url)}</a>',
        ]
        if self.web_dns_url:
            lines.append(f'• MagicDNS：<a href="{html.escape(self.web_dns_url, quote=True)}">{html.escape(self.web_dns_url)}</a>')
        lines.extend([
            '',
            '🔒 僅綁定 Tailscale 內網介面，外部網路與區網其他設備無法連入，手機開啟 Tailscale 即可直接瀏覽完整大表格與匯出 CSV。',
        ])
        buttons = [
            [Button.url('🌐 用瀏覽器打開完整網頁版', self.web_url)],
            [Button.inline('📋 瀏覽群組／頻道', data=b'back:chats')],
        ]
        return '\n'.join(lines), buttons

    async def _send_cross_chat_csv(self, event, state, month, months, emoji_idx, sort_mode, scope):
        await event.answer('正在產生跨群組 CSV…')
        chat_stores = self._collect_chat_stores(state, month, months, scope=scope)
        emojis = state.top_emojis
        emoji, emoji_idx = resolve_emoji_filter(emojis, emoji_idx)
        keyword = state.top_keyword
        mode_tag = '黑馬榜' if sort_mode == 'darkhorse' else '熱門榜'
        kw_part = f'-{keyword}' if keyword else ''
        raw_name = f"跨群組{mode_tag}-{month}-{months}M-{emoji or '全部反應'}{kw_part}.csv"
        filename = ''.join('_' if c in '/\\:*?"<>|' or ord(c) < 32 else c for c in raw_name)

        def build_bytes():
            return b''.join(cross_chat_csv_chunks(chat_stores, emoji=emoji, keyword=keyword, sort_mode=sort_mode))

        payload = await asyncio.to_thread(build_bytes)
        buf = io.BytesIO(payload)
        buf.name = filename
        await self.bot.send_file(event.chat_id, buf, caption=f'📥 {filename}')

    async def build_status_message(self, state):
        lines = ['📡 <b>機器人目前狀態</b>']
        buttons = []

        active_short = state.active_job_short
        active_meta = state.jobs.get(active_short) if active_short else None
        active_running = False
        if active_meta:
            try:
                st = await self._run_backend(self.rankings.job_status(active_meta['job_id']))
                status = st.get('status')
                if status in ('queued', 'reading_cache', 'running', 'waiting', 'finalizing'):
                    active_running = True
                    lines.append('')
                    lines.append(format_progress_text(
                        active_meta['chat_title'], active_meta.get('month', ''), active_meta.get('months', 1), st
                    ))
                    buttons.append([Button.inline('⏹ 取消目前查詢', data=f'x:{active_short}'.encode())])
            except ValueError:
                pass

        if not active_running:
            lines.append('任務：目前閒置（可立即查詢）')

        cd = self._cooldown_snapshot()
        if cd:
            lines.append(
                f"⚠️ 限流冷卻中：預計 {html.escape(format_resume_at(cd['until']))}（第 {cd['streak']} 次）"
            )
            lines.append('💡 冷卻期間，有 ⚡ 標記的已快取群組仍可直接秒開。')
        else:
            lines.append('限流狀態：正常（無冷卻）')

        details = self._cached_details()
        total_months = sum(len(v['months']) for v in details.values())
        total_bytes = sum(v['bytes'] for v in details.values())
        lines.append(f'本機快取：{len(details)} 個群組／頻道（{total_months} 個月，{format_bytes(total_bytes)}）')

        as_cfg = self.auto_sync
        as_state = f"每日 {int(as_cfg.get('hour', 4)):02d}:{int(as_cfg.get('minute', 0)):02d}" if as_cfg.get('enabled') else '已關閉'
        lines.append(f'自動預抓：{as_state}')

        dg_cfg = self.digest
        if dg_cfg.get('enabled'):
            dg_freq = '每週日' if dg_cfg.get('frequency', 'weekly') == 'weekly' else '每天'
            dg_state = f"{dg_freq} {int(dg_cfg.get('hour', 21)):02d}:00"
        else:
            dg_state = '已關閉'
        lines.append(f'精華推播：{dg_state}')

        if self.web_url:
            lines.append(f'網頁版：<a href="{html.escape(self.web_url, quote=True)}">{html.escape(self.web_url)}</a>')

        this_m = recent_months(1)[0]
        buttons.append([
            Button.inline('💾 快取總覽', data=b'cmd:cache'),
            Button.inline('🌟 跨群組總榜', data=f't:{this_m}:1:-1:h:a:0'.encode()),
        ])
        row2 = [
            Button.inline('📬 精華推播', data=b'cmd:digest'),
            Button.inline('🔍 瀏覽群組', data=b'back:chats'),
        ]
        if self.web_url:
            row2.insert(0, Button.url('🌐 網頁版', self.web_url))
        buttons.append(row2)
        return '\n'.join(lines), buttons

    def register_handlers(self):
        @self.bot.on(events.NewMessage(incoming=True))
        async def on_message(event):
            if not event.is_private:
                return
            sender_id = event.sender_id
            if not self.is_allowed(sender_id):
                log.warning('已拒絕未授權使用者：%s', sender_id)
                return

            self.last_user_activity = time.monotonic()
            state = self.state_for(sender_id)

            # Ignore self-triggered preview forwards from user_client into this bot chat
            fwd = getattr(event, 'forward', None)
            if fwd is not None and time.monotonic() < self.suppress_forward_until:
                return

            # Support forwarding any message from a channel/group to jump directly to its ranking picker
            fwd_chat_id = getattr(fwd, 'chat_id', None) if fwd else None
            if fwd_chat_id is not None:
                state.pending_keyword = None
                msg = await event.respond('🔍 正在辨識轉傳來源群組／頻道…')
                try:
                    await self.load_chats(state, force=not state.all_chats)
                    target_id = str(fwd_chat_id)
                    state.query = ''
                    state.filtered_chats = filter_chats(state.all_chats, '', self.favorites, cached_map=self._cached_map())
                    match_idx = next((i for i, c in enumerate(state.filtered_chats) if c['id'] == target_id), None)
                    if match_idx is None:
                        await msg.edit(
                            '找不到此轉傳來源（僅支援你已加入的群組／頻道，若剛加入請先傳 /refresh）。',
                            buttons=[[Button.inline('🔍 瀏覽全部群組', data=b'back:chats')]],
                        )
                        return
                    await self._show_range_picker(msg, state, match_idx, edit=True)
                except Exception as exc:
                    log.exception('Failed to handle forwarded message')
                    await msg.edit(f'❌ 無法辨識轉傳來源：{exc}')
                return

            text = (event.raw_text or '').strip()
            if not text:
                return

            # If waiting for a keyword filter on an active ranking view or /top view
            if state.pending_keyword and not text.startswith('/'):
                pending = state.pending_keyword
                state.pending_keyword = None
                if pending.get('target') == 'top':
                    state.top_keyword = text
                    msg = await event.respond('🔍 正在套用跨群組關鍵字篩選…')
                    top_text, buttons = await self.build_cross_chat_top(
                        state, pending['month'], pending['months'], 0,
                        emoji_idx=pending['emoji_idx'], sort_mode=pending['sort_mode'], scope=pending['scope'],
                    )
                    await msg.edit(top_text, parse_mode='html', buttons=buttons, link_preview=False)
                    return
                meta = state.jobs.get(pending['job_short'])
                if meta:
                    meta['keyword'] = text
                    msg = await event.respond('🔍 正在套用關鍵字篩選…')
                    await self._render_ranking(
                        msg, state, pending['job_short'], pending['mode'], pending['emoji_idx'], 0, is_callback=False
                    )
                    return

            if text == '/cancel':
                state.pending_keyword = None
                await event.respond('已取消輸入。')
                return

            state.pending_keyword = None

            if text in ('/start', '/help'):
                this_m = recent_months(1)[0]
                start_btns = [
                    *recent_buttons(),
                    [
                        Button.inline('🔍 瀏覽群組', data=b'back:chats'),
                        Button.inline('🌟 跨群組總榜', data=f't:{this_m}:1:-1:h:a:0'.encode()),
                    ],
                    [
                        Button.inline('📬 精華推播', data=b'cmd:digest'),
                        Button.inline('💾 快取總覽', data=b'cmd:cache'),
                        Button.inline('🌙 自動預抓', data=b'cmd:autosync'),
                    ],
                ]
                if self.web_url:
                    start_btns.append([Button.url('🌐 用瀏覽器打開完整網頁版', self.web_url)])
                await event.respond(
                    '👋 <b>TG ReactSort 訊息排行榜機器人</b>\n\n'
                    '• <code>/rank</code> — 瀏覽群組／頻道（⭐ 常用與 ⚡ 快取自動置頂）\n'
                    '• <code>/rank 關鍵字</code> 或直接打字 — 搜尋群組名稱\n'
                    '• <b>轉傳任意群組／頻道訊息</b> — 直接跳到該群組排行榜\n'
                    '• <code>/top [關鍵字]</code> — 跨群組總榜（支援表情篩選、⚖️ 黑馬模式、👁 原貼文預覽）\n'
                    '• /today 或 /week — 近 24 小時或 7 天熱門榜，可加關鍵字，例如 /week 美食\n'
                    '• <code>/digest</code> — 每週／每日跨頻道精華自動推播\n'
                    '• <code>/web</code> — 開啟 Tailscale 手機／電腦完整網頁版\n'
                    '• <code>/cache</code> — 查看已快取群組、月份與空間\n'
                    '• <code>/autosync</code> — 管理每日凌晨自動預抓排程\n'
                    '• <code>/watch [@頻道]</code> — 追蹤未訂閱的公開頻道並背景慢慢快取\n'
                    '• <code>/status</code> — 查看背景同步進度與限流冷卻\n'
                    '• <code>/refresh</code> — 重新整理群組／頻道清單\n',
                    parse_mode='html',
                    buttons=start_btns,
                )
                return

            if text == '/web':
                web_text, buttons = self.build_web_message()
                await event.respond(web_text, parse_mode='html', buttons=buttons, link_preview=False)
                return

            if text == '/watch' or text.startswith('/watch '):
                arg = text[6:].strip()
                if not arg:
                    w_text, buttons = self.build_watch_message()
                    await event.respond(w_text, parse_mode='html', buttons=buttons, link_preview=False)
                    return
                msg = await event.respond(f'🔍 正在解析公開頻道 {html.escape(arg)}…', parse_mode='html')
                try:
                    info = await self._run_backend(self.rankings.resolve_public_chat(arg))
                    if not any(str(w.get('id')) == str(info['id']) for w in self.watched_chats):
                        self.watched_chats.append({
                            'id': str(info['id']),
                            'title': info['title'],
                            'kind': info.get('kind', 'channel'),
                            'username': info.get('username', ''),
                        })
                        self._save_prefs()
                    if state.all_chats:
                        state.all_chats = self._merge_watched(state.all_chats)
                    w_text, buttons = self.build_watch_message()
                    await msg.edit(
                        f"✅ 已加入未訂閱追蹤：<b>{html.escape(info['title'])}</b> (@{html.escape(info.get('username', ''))})\n\n" + w_text,
                        parse_mode='html',
                        buttons=buttons,
                        link_preview=False,
                    )
                except Exception as exc:
                    await msg.edit(f'❌ 無法加入追蹤：{html.escape(str(exc))}', parse_mode='html')
                return

            if text.startswith('/unwatch '):
                arg = text[9:].strip().lstrip('@').lower()
                before = len(self.watched_chats)
                self.watched_chats = [
                    w for w in self.watched_chats
                    if (w.get('username') or '').lower() != arg and str(w.get('id')) != arg
                ]
                if len(self.watched_chats) < before:
                    self._save_prefs()
                    w_text, buttons = self.build_watch_message()
                    await event.respond('🗑️ 已從追蹤清單移除。\n\n' + w_text, parse_mode='html', buttons=buttons, link_preview=False)
                else:
                    await event.respond('追蹤清單中找不到該頻道。')
                return

            if text == '/status':
                status_text, buttons = await self.build_status_message(state)
                await event.respond(status_text, parse_mode='html', buttons=buttons)
                return

            if text == '/cache':
                cache_text, buttons = await self.build_cache_overview(state)
                await event.respond(cache_text, parse_mode='html', buttons=buttons)
                return

            if text == '/autosync':
                as_text, buttons = self.build_autosync_message()
                await event.respond(as_text, parse_mode='html', buttons=buttons)
                return

            command, *args = text.split(maxsplit=1)
            if command in ('/today', '/week'):
                keyword = args[0] if args else ''
                if len(keyword) > 100:
                    await event.respond('請將搜尋關鍵字縮短至 100 字以內。')
                    return
                report, buttons = await self.build_digest_report(
                    quick='daily' if command == '/today' else 'weekly', keyword=keyword
                )
                await event.respond(report, parse_mode='html', buttons=buttons, link_preview=False)
                return

            if text == '/digest':
                dg_text, buttons = self.build_digest_settings_message()
                await event.respond(dg_text, parse_mode='html', buttons=buttons)
                return

            if text == '/top' or text.startswith('/top '):
                kw = text[4:].strip()
                state.top_keyword = kw
                msg = await event.respond('🌟 正在彙整本機快取跨群組總榜…')
                try:
                    top_text, buttons = await self.build_cross_chat_top(state, recent_months(1)[0], 1, 0)
                    await msg.edit(top_text, parse_mode='html', buttons=buttons, link_preview=False)
                except Exception as exc:
                    log.exception('Failed to build cross-chat top')
                    await msg.edit(f'❌ 無法產生跨群組總榜：{exc}')
                return

            if text == '/refresh':
                msg = await event.respond('🔄 正在重新整理群組／頻道清單…')
                try:
                    state.query = ''
                    state.chat_page = 0
                    chats, used_cache = await self.load_chats(state, force=True)
                    await self._show_chat_list(msg, chats, '', 0, edit=True, busy_note=used_cache)
                except Exception as exc:
                    await msg.edit(f'❌ 無法載入清單：{exc}')
                return

            if text.startswith('/rank'):
                query = text[5:].strip()
            elif text.startswith('/'):
                await event.respond('支援指令：/rank、/top、/today、/week、/digest、/web、/cache、/autosync、/status、/refresh、/help。')
                return
            else:
                query = text

            msg = await event.respond('🔍 正在載入群組／頻道清單…')
            try:
                _, used_cache = await self.load_chats(state, force=not state.all_chats)
                state.query = query
                state.chat_page = 0
                state.filtered_chats = filter_chats(state.all_chats, query, self.favorites, cached_map=self._cached_map())
                await self._show_chat_list(msg, state.filtered_chats, query, 0, edit=True, busy_note=used_cache)
            except Exception as exc:
                log.exception('Failed to load chats')
                await msg.edit(f'❌ 無法載入群組清單：{exc}')

        @self.bot.on(events.CallbackQuery)
        async def on_callback(event):
            sender_id = event.sender_id
            if not self.is_allowed(sender_id):
                await event.answer('無權限使用此機器人。', alert=True)
                return

            data = (event.data or b'').decode('utf-8', errors='ignore')
            if data == 'noop':
                await event.answer()
                return

            self.last_user_activity = time.monotonic()
            state = self.state_for(sender_id)
            try:
                await self._handle_callback(event, state, data)
            except MessageNotModifiedError:
                await event.answer()
            except Exception as exc:
                log.exception('Callback handling failed for %s', data)
                await event.answer(f'操作失敗：{exc}', alert=True)

    async def _show_chat_list(self, target, chats, query, page, edit=True, busy_note=False):
        cached_map = self._cached_map()
        if not chats:
            text = f'找不到符合「{html.escape(query)}」的群組或頻道。' if query else '目前帳號沒有可查詢的群組或頻道。'
            buttons = [[Button.inline('🔄 顯示全部群組', data=b'cr')]]
        else:
            title = f'🔍 搜尋「{html.escape(query)}」（共 {len(chats)} 個）' if query else f'📋 請選擇群組或頻道（共 {len(chats)} 個）'
            subtitle = '⭐ 常用置頂 · ⚡ 已有快取可秒開（直接打字可篩選）'
            if busy_note:
                subtitle += '\n⏳ 背景同步進行中，目前顯示快取清單（⚡ 群組仍可直接秒開）'
            text = f'<b>{title}</b>\n{subtitle}'
            buttons = build_chat_buttons(chats, page=page, favorites=self.favorites, cached_map=cached_map)
        if edit:
            await target.edit(text, parse_mode='html', buttons=buttons)
        else:
            await target.respond(text, parse_mode='html', buttons=buttons)

    async def _show_range_picker(self, target, state, idx, edit=True):
        chat = state.filtered_chats[idx]
        is_fav = chat['id'] in self.favorites
        cached_months = self._cached_map().get(chat['id'], [])
        cache_note = f"\n💾 本機已快取 {len(cached_months)} 個月（{cached_months[0]} ～ {cached_months[-1]}）" if cached_months else ''
        text = f"📌 <b>{html.escape(chat['title'])}</b>{cache_note}\n請選擇要統計的時間範圍："
        buttons = build_range_buttons(
            idx, is_favorite=is_fav, cached_months=cached_months, chat_id=chat['id'], web_url=self.web_url
        )
        if edit:
            await target.edit(text, parse_mode='html', buttons=buttons)
        else:
            await target.respond(text, parse_mode='html', buttons=buttons)

    async def _handle_callback(self, event, state, data):
        parts = data.split(':')
        action = parts[0]

        if action == 'cmd' and len(parts) == 2:
            await event.answer()
            if parts[1] in ('today', 'week'):
                text, buttons = await self.build_digest_report(quick='daily' if parts[1] == 'today' else 'weekly')
                await event.edit(text, parse_mode='html', buttons=buttons, link_preview=False)
            elif parts[1] == 'cache':
                text, buttons = await self.build_cache_overview(state)
                await event.edit(text, parse_mode='html', buttons=buttons)
            elif parts[1] == 'autosync':
                text, buttons = self.build_autosync_message()
                await event.edit(text, parse_mode='html', buttons=buttons)
            elif parts[1] == 'digest':
                text, buttons = self.build_digest_settings_message()
                await event.edit(text, parse_mode='html', buttons=buttons)
            return

        if action == 'top' and len(parts) == 4:
            month, months, page = parts[1], int(parts[2]), max(0, int(parts[3]))
            await event.answer()
            text, buttons = await self.build_cross_chat_top(state, month, months, page)
            await event.edit(text, parse_mode='html', buttons=buttons, link_preview=False)
            return

        if action in ('t', 'tpv') and len(parts) == 7:
            month, months, emoji_idx = parts[1], int(parts[2]), int(parts[3])
            sort_mode = 'darkhorse' if parts[4] == 'd' else 'hot'
            scope = 'favorites' if parts[5] == 'f' else 'all'
            page = max(0, int(parts[6]))
            await event.answer()
            text, buttons = await self.build_cross_chat_top(
                state, month, months, page,
                emoji_idx=emoji_idx, sort_mode=sort_mode, scope=scope,
                show_preview=(action == 'tpv'),
            )
            await event.edit(text, parse_mode='html', buttons=buttons, link_preview=False)
            return

        if action == 'tkw' and len(parts) == 6:
            month, months, emoji_idx = parts[1], int(parts[2]), int(parts[3])
            sort_mode = 'darkhorse' if parts[4] == 'd' else 'hot'
            scope = 'favorites' if parts[5] == 'f' else 'all'
            state.pending_keyword = {
                'target': 'top', 'month': month, 'months': months,
                'emoji_idx': emoji_idx, 'sort_mode': sort_mode, 'scope': scope,
            }
            await event.answer()
            await event.respond('🔍 請直接輸入跨群組篩選關鍵字（輸入 /cancel 取消）：')
            return

        if action == 'tkc' and len(parts) == 6:
            month, months, emoji_idx = parts[1], int(parts[2]), int(parts[3])
            sort_mode = 'darkhorse' if parts[4] == 'd' else 'hot'
            scope = 'favorites' if parts[5] == 'f' else 'all'
            state.top_keyword = ''
            await event.answer('已清除關鍵字')
            text, buttons = await self.build_cross_chat_top(
                state, month, months, 0, emoji_idx=emoji_idx, sort_mode=sort_mode, scope=scope
            )
            await event.edit(text, parse_mode='html', buttons=buttons, link_preview=False)
            return

        if action == 'tcsv' and len(parts) == 6:
            month, months, emoji_idx = parts[1], int(parts[2]), int(parts[3])
            sort_mode = 'darkhorse' if parts[4] == 'd' else 'hot'
            scope = 'favorites' if parts[5] == 'f' else 'all'
            await self._send_cross_chat_csv(event, state, month, months, emoji_idx, sort_mode, scope)
            return

        if action == 'tpi' and len(parts) == 8:
            month, months, emoji_idx = parts[1], int(parts[2]), int(parts[3])
            sort_mode = 'darkhorse' if parts[4] == 'd' else 'hot'
            scope = 'favorites' if parts[5] == 'f' else 'all'
            page = max(0, int(parts[6]))
            sel = parts[7]
            await event.answer('正在擷取原貼文預覽…')
            chat_stores = self._collect_chat_stores(state, month, months, scope=scope)
            emojis = state.top_emojis
            emoji, emoji_idx = resolve_emoji_filter(emojis, emoji_idx)
            data_page = await asyncio.to_thread(
                cross_chat_top, chat_stores, page * ITEMS_PER_PAGE, ITEMS_PER_PAGE, state.top_keyword, emoji, sort_mode
            )
            msgs = data_page['messages']
            indices = list(range(min(3, len(msgs)))) if sel == 'top3' else ([int(sel)] if sel.isdecimal() and int(sel) < len(msgs) else [])
            for i in indices:
                row = msgs[i]
                rank_num = page * ITEMS_PER_PAGE + i + 1
                await self.preview_ranked_item(event.chat_id, row['chat_id'], row['chat_title'], row, rank_num)
            return

        if action == 'dg':
            if len(parts) == 2 and parts[1] == 'toggle':
                self.digest['enabled'] = not self.digest.get('enabled', True)
                self._save_prefs()
                await event.answer('已開啟精華推播' if self.digest['enabled'] else '已關閉精華推播')
            elif len(parts) == 3 and parts[1] == 'freq' and parts[2] in ('weekly', 'daily'):
                self.digest['frequency'] = parts[2]
                self._save_prefs()
                await event.answer('已設為每週日推播' if parts[2] == 'weekly' else '已設為每天推播')
            elif len(parts) == 3 and parts[1] == 'hour' and parts[2].isdecimal():
                self.digest['hour'] = int(parts[2])
                self.digest['minute'] = 0
                self._save_prefs()
                await event.answer(f"已設為 {int(parts[2]):02d}:00 推播")
            elif len(parts) == 3 and parts[1] == 'mode' and parts[2] in ('hot', 'darkhorse'):
                self.digest['mode'] = parts[2]
                self._save_prefs()
                await event.answer('已切換為黑馬模式' if parts[2] == 'darkhorse' else '已切換為熱門模式')
            elif len(parts) == 3 and parts[1] == 'scope' and parts[2] in ('all', 'favorites'):
                self.digest['scope'] = parts[2]
                self._save_prefs()
                await event.answer('已切換為僅常用群組' if parts[2] == 'favorites' else '已切換為全部快取群組')
            elif len(parts) == 2 and parts[1] == 'now':
                await event.answer('正在產生精華懶人包…')
                await self.send_digest_now(dest_chat_id=event.chat_id, silent=False, sync_first=False)
                text, buttons = self.build_digest_settings_message()
                await event.edit(text, parse_mode='html', buttons=buttons)
                return
            text, buttons = self.build_digest_settings_message()
            await event.edit(text, parse_mode='html', buttons=buttons)
            return

        if action == 'as':
            if len(parts) == 2 and parts[1] == 'idle':
                self.auto_sync['idle_cache'] = not self.auto_sync.get('idle_cache', True)
                self._save_prefs()
                await event.answer('已開啟閒置慢速快取' if self.auto_sync['idle_cache'] else '已關閉閒置慢速快取')
                text, buttons = self.build_autosync_message()
                await event.edit(text, parse_mode='html', buttons=buttons)
                return
            if len(parts) == 2 and parts[1] == 'toggle':
                self.auto_sync['enabled'] = not self.auto_sync.get('enabled', True)
                self._save_prefs()
                await event.answer('已開啟自動預抓' if self.auto_sync['enabled'] else '已關閉自動預抓')
                text, buttons = self.build_autosync_message()
                await event.edit(text, parse_mode='html', buttons=buttons)
                return
            if len(parts) == 3 and parts[1] == 'time':
                hour = int(parts[2])
                if 0 <= hour <= 23:
                    self.auto_sync['hour'] = hour
                    self.auto_sync['minute'] = 0
                    self._save_prefs()
                    await event.answer(f'已設為每日 {hour:02d}:00 預抓')
                    text, buttons = self.build_autosync_message()
                    await event.edit(text, parse_mode='html', buttons=buttons)
                return
            if len(parts) == 2 and parts[1] == 'now':
                if self.autosync_running:
                    await event.answer('背景預抓正在執行中，請稍候。', alert=True)
                    return
                if self._is_backend_busy():
                    await event.answer('目前有查詢正在執行，請稍後再試。', alert=True)
                    return
                await event.answer('已啟動背景預抓本月新訊息，完成後會通知你！')
                asyncio.create_task(self.run_autosync_once(notify_chat_id=event.chat_id, silent=False))
                text, buttons = self.build_autosync_message()
                await event.edit(text, parse_mode='html', buttons=buttons)
                return

        if action == 'cc' and len(parts) == 2:
            cid = parts[1]
            await event.answer('讀取本機快取…')
            known = state.all_chats or load_dialogs_cache(self.data_dir)
            if not state.all_chats and known:
                state.all_chats = known
            if state.all_chats:
                state.filtered_chats = filter_chats(state.all_chats, '', self.favorites, cached_map=self._cached_map())
            idx = next((i for i, c in enumerate(state.filtered_chats) if c['id'] == cid), None)
            chat_meta = state.filtered_chats[idx] if idx is not None else {'id': cid, 'title': cid, 'kind': 'channel'}
            if idx is None:
                state.filtered_chats.insert(0, chat_meta)
                idx = 0
            this_month = recent_months(1)[0]
            started = await self._run_backend(
                self.rankings.start_job(cid, this_month, 12, refresh_closed=False, cache_only=True, chat_meta=chat_meta)
            )
            job_short = state.register_job(started['id'], idx, chat_meta['title'], month=this_month, months=12)
            await self._watch_job(event, state, job_short, chat_meta['title'], this_month, 12, poll_interval=0.1)
            return

        if action == 'back' and len(parts) >= 2 and parts[1] == 'chats':
            await event.answer()
            chats, used_cache = await self.load_chats(state, force=not state.all_chats)
            await self._show_chat_list(event, chats, state.query, state.chat_page, edit=True, busy_note=used_cache)
            return

        if action == 'cr':
            await event.answer('正在重新整理…')
            state.query = ''
            state.chat_page = 0
            chats, used_cache = await self.load_chats(state, force=True)
            await self._show_chat_list(event, chats, '', 0, edit=True, busy_note=used_cache)
            return

        if action == 'cp' and len(parts) == 2:
            await event.answer()
            state.chat_page = max(0, int(parts[1]))
            await self._show_chat_list(event, state.filtered_chats, state.query, state.chat_page, edit=True)
            return

        if action == 'c' and len(parts) == 2:
            idx = int(parts[1])
            if not (0 <= idx < len(state.filtered_chats)):
                await event.answer('清單已過期，請重新輸入 /rank。', alert=True)
                return
            await event.answer()
            await self._show_range_picker(event, state, idx, edit=True)
            return

        if action == 'fav' and len(parts) == 2:
            idx = int(parts[1])
            if not (0 <= idx < len(state.filtered_chats)):
                await event.answer('清單已過期，請重新輸入 /rank。', alert=True)
                return
            chat = state.filtered_chats[idx]
            cid = chat['id']
            if cid in self.favorites:
                self.favorites = [x for x in self.favorites if x != cid]
                toast = '已取消釘選'
            else:
                self.favorites = [cid] + [x for x in self.favorites if x != cid]
                toast = '已釘選至常用群組 ⭐'
            self._save_prefs()
            await event.answer(toast)
            await self._show_range_picker(event, state, idx, edit=True)
            return

        if action == 'mp' and len(parts) == 2:
            idx = int(parts[1])
            if not (0 <= idx < len(state.filtered_chats)):
                await event.answer('清單已過期，請重新輸入 /rank。', alert=True)
                return
            await event.answer()
            chat = state.filtered_chats[idx]
            await event.edit(
                f"📅 <b>{html.escape(chat['title'])}</b>\n請選擇截止月份：",
                parse_mode='html',
                buttons=build_month_picker_buttons(idx),
            )
            return

        if action == 'ms' and len(parts) == 3:
            idx = int(parts[1])
            month = parts[2]
            if not (0 <= idx < len(state.filtered_chats)):
                await event.answer('清單已過期，請重新輸入 /rank。', alert=True)
                return
            await event.answer()
            chat = state.filtered_chats[idx]
            await event.edit(
                f"📅 <b>{html.escape(chat['title'])}</b>\n截止月份：<b>{html.escape(month)}</b>\n請選擇時間長度：",
                parse_mode='html',
                buttons=build_period_for_month_buttons(idx, month),
            )
            return

        if action in ('m', 'mf', 'q') and len(parts) == 4:
            idx = int(parts[1])
            month = parts[2]
            months = int(parts[3])
            if months not in PERIOD_MONTHS or not (0 <= idx < len(state.filtered_chats)):
                await event.answer('參數無效或清單已過期，請重試。', alert=True)
                return
            chat = state.filtered_chats[idx]
            cache_only = action == 'q'
            refresh_closed = action == 'mf'
            if not cache_only and self.idle_job_id:
                try:
                    await self._run_backend(self.rankings.cancel_job(self.idle_job_id))
                except Exception:
                    pass
            await event.answer('讀取本機快取…' if cache_only else '開始查詢…')
            started = await self._run_backend(
                self.rankings.start_job(
                    chat['id'], month, months,
                    refresh_closed=refresh_closed,
                    cache_only=cache_only,
                    chat_meta=chat,
                )
            )
            job_id = started['id']
            job_short = state.register_job(job_id, idx, chat['title'], month=month, months=months)
            if not cache_only:
                state.active_job_short = job_short
                if state.active_watcher and not state.active_watcher.done():
                    state.active_watcher.cancel()
                state.active_watcher = asyncio.create_task(
                    self._watch_job(event, state, job_short, chat['title'], month, months)
                )
            else:
                await self._watch_job(event, state, job_short, chat['title'], month, months, poll_interval=0.1)
            return

        if action == 'x' and len(parts) == 2:
            meta = state.jobs.get(parts[1])
            if not meta:
                await event.answer('查詢已結束或不存在。')
                return
            await self._run_backend(self.rankings.cancel_job(meta['job_id']))
            if state.active_job_short == parts[1]:
                state.active_job_short = None
            await event.answer('已要求取消查詢（已同步的月份快取會保留）。')
            return

        if action == 'kw' and len(parts) == 4:
            job_short, mode, emoji_idx = parts[1], parts[2], int(parts[3])
            if job_short not in state.jobs:
                await event.answer('此排行榜已過期，請重新查詢。', alert=True)
                return
            state.pending_keyword = {'target': 'job', 'job_short': job_short, 'mode': mode, 'emoji_idx': emoji_idx}
            await event.answer()
            await event.respond('🔍 請直接輸入要篩選的關鍵字（輸入 /cancel 取消）：')
            return

        if action == 'kwc' and len(parts) == 4:
            job_short, mode, emoji_idx = parts[1], parts[2], int(parts[3])
            meta = state.jobs.get(job_short)
            if not meta:
                await event.answer('此排行榜已過期，請重新查詢。', alert=True)
                return
            meta['keyword'] = ''
            await self._render_ranking(event, state, job_short, mode, emoji_idx, 0)
            return

        if action in ('v', 'pv') and len(parts) == 5:
            job_short, mode, emoji_idx, page = parts[1], parts[2], int(parts[3]), max(0, int(parts[4]))
            meta = state.jobs.get(job_short)
            if meta:
                meta['viewing_preview'] = True
            await self._render_ranking(
                event, state, job_short, mode, emoji_idx, page, show_preview=(action == 'pv')
            )
            return

        if action == 'pi' and len(parts) == 6:
            job_short, mode, emoji_idx, page, sel = parts[1], parts[2], int(parts[3]), max(0, int(parts[4])), parts[5]
            meta = state.jobs.get(job_short)
            if not meta:
                await event.answer('此排行榜已過期，請重新查詢。', alert=True)
                return
            await event.answer('正在擷取原貼文預覽…')
            cached = mode == 'c'
            live = mode == 'l'
            _, result = await self._run_backend(self.rankings.export_info(meta['job_id'], cached=cached, live=live))
            emojis = list(result.get('emojis') or [])
            emoji, emoji_idx = resolve_emoji_filter(emojis, emoji_idx)
            keyword = meta.get('keyword', '')
            page_data = await self._run_backend(
                self.rankings.get_page(meta['job_id'], emoji, page * ITEMS_PER_PAGE, cached=cached, live=live, keyword=keyword)
            )
            msgs = page_data['messages'][:ITEMS_PER_PAGE]
            chat_id = result['chat']['id']
            chat_title = result['chat']['title']
            indices = list(range(min(3, len(msgs)))) if sel == 'top3' else ([int(sel)] if sel.isdecimal() and int(sel) < len(msgs) else [])
            for i in indices:
                row = msgs[i]
                row_with_score = {**row, 'score': row['reactions'].get(emoji, 0) if emoji else row['total']}
                rank_num = page * ITEMS_PER_PAGE + i + 1
                await self.preview_ranked_item(event.chat_id, chat_id, chat_title, row_with_score, rank_num)
            return

        if action == 'csv' and len(parts) == 4:
            job_short, mode, emoji_idx = parts[1], parts[2], int(parts[3])
            await self._send_csv(event, state, job_short, mode, emoji_idx)
            return

        await event.answer('不支援的操作。')

    async def _watch_job(self, event, state, job_short, chat_title, month, months, poll_interval=PROGRESS_INTERVAL):
        meta = state.jobs.get(job_short)
        if not meta:
            return
        job_id = meta['job_id']
        last_text = ''
        try:
            while True:
                status_data = await self._run_backend(self.rankings.job_status(job_id))
                status = status_data.get('status')
                if status == 'done':
                    if state.active_job_short == job_short:
                        state.active_job_short = None
                    if not meta.get('viewing_preview'):
                        await self._render_ranking(event, state, job_short, 'f', -1, 0)
                    elif self.bot is not None and getattr(event, 'chat_id', None) is not None:
                        period = format_period_short(months)
                        await self.bot.send_message(
                            event.chat_id,
                            f'✅ <b>{html.escape(chat_title)}</b>（{html.escape(month)} · {period}）背景同步已完成！',
                            parse_mode='html',
                            buttons=[[Button.inline('🏆 查看完整排行榜', data=f'v:{job_short}:f:-1:0'.encode())]],
                        )
                    return
                if status in ('cancelled', 'error'):
                    if state.active_job_short == job_short:
                        state.active_job_short = None
                    if not meta.get('viewing_preview'):
                        text = format_progress_text(chat_title, month, months, status_data)
                        buttons = [[
                            Button.inline('📅 重新選擇時間', data=f"c:{meta['chat_idx']}".encode()),
                            Button.inline('📋 換群組', data=b'back:chats'),
                        ]]
                        await event.edit(text, parse_mode='html', buttons=buttons)
                    return

                if not meta.get('viewing_preview'):
                    text = format_progress_text(chat_title, month, months, status_data)
                    buttons = [[Button.inline('⏹ 取消查詢', data=f'x:{job_short}'.encode())]]
                    if status_data.get('cached_result'):
                        buttons.insert(0, [Button.inline('⚡ 先看快取排行榜', data=f'v:{job_short}:c:-1:0'.encode())])
                    elif status_data.get('live_result'):
                        buttons.insert(0, [Button.inline('👀 先看目前進度排行', data=f'v:{job_short}:l:-1:0'.encode())])

                    if text != last_text:
                        try:
                            await event.edit(text, parse_mode='html', buttons=buttons)
                            last_text = text
                        except MessageNotModifiedError:
                            pass
                await asyncio.sleep(poll_interval)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            log.exception('Watcher failed for job %s', job_id)
            try:
                await event.edit(f'❌ 追蹤進度時發生錯誤：{html.escape(str(exc))}', parse_mode='html')
            except Exception:
                pass

    async def _render_ranking(self, event, state, job_short, mode, emoji_idx, page, is_callback=True, show_preview=False):
        meta = state.jobs.get(job_short)
        if not meta:
            if is_callback:
                await event.answer('此排行榜已過期，請重新查詢。', alert=True)
            else:
                await event.edit('此排行榜已過期，請重新查詢。')
            return
        cached = mode == 'c'
        live = mode == 'l'
        try:
            _, result = await self._run_backend(self.rankings.export_info(meta['job_id'], cached=cached, live=live))
        except ValueError:
            if is_callback:
                await event.answer('同步尚未完成或結果已過期，請稍候再試。', alert=True)
            else:
                await event.edit('同步尚未完成或結果已過期，請稍候再試。')
            return
        if is_callback:
            await event.answer()
        emojis = list(result.get('emojis') or [])
        meta['emojis'] = emojis
        emoji, emoji_idx = resolve_emoji_filter(emojis, emoji_idx)
        if emoji == '':
            emoji_idx = -1
        keyword = meta.get('keyword', '')
        page_data = await self._run_backend(
            self.rankings.get_page(
                meta['job_id'], emoji, page * ITEMS_PER_PAGE, cached=cached, live=live, keyword=keyword
            )
        )
        shown = page_data['messages'][:ITEMS_PER_PAGE]
        page_data = {
            **page_data,
            'messages': shown,
        }
        deep_link = ''
        if self.web_url:
            deep_link = build_web_deep_link(
                self.web_url,
                chat_id=result['chat']['id'],
                month=result.get('month', ''),
                months=result.get('months', 1),
                emoji=emoji,
            )
        text = format_ranking_message(result, page_data, emoji, page, page_size=ITEMS_PER_PAGE, keyword=keyword)
        buttons = build_ranking_buttons(
            job_short, mode, emojis, emoji_idx, page, page_data['matches'], meta['chat_idx'],
            page_size=ITEMS_PER_PAGE, keyword=keyword, show_preview=show_preview, shown_count=len(shown),
            web_deep_link=deep_link,
        )
        await event.edit(text, parse_mode='html', buttons=buttons, link_preview=False)

    async def _send_csv(self, event, state, job_short, mode, emoji_idx):
        meta = state.jobs.get(job_short)
        if not meta:
            await event.answer('此排行榜已過期，請重新查詢。', alert=True)
            return
        await event.answer('正在產生 CSV…')
        cached = mode == 'c'
        live = mode == 'l'
        path, result = await self._run_backend(self.rankings.export_info(meta['job_id'], cached=cached, live=live))
        emojis = meta.get('emojis') or result.get('emojis') or []
        emoji, emoji_idx = resolve_emoji_filter(emojis, emoji_idx)
        keyword = meta.get('keyword', '')
        months_str = result['month'] if result['start_month'] == result['month'] else f"{result['start_month']}-{result['month']}"
        kw_part = f'-{keyword}' if keyword else ''
        raw_name = f"{result['chat']['title']}-{months_str}-{emoji or '全部反應'}{kw_part}.csv"
        filename = ''.join('_' if c in '/\\:*?"<>|' or ord(c) < 32 else c for c in raw_name)

        def build_csv_bytes():
            return b''.join(csv_chunks(path, emoji, keyword=keyword))

        payload = await asyncio.to_thread(build_csv_bytes)
        buf = io.BytesIO(payload)
        buf.name = filename
        await self.bot.send_file(event.chat_id, buf, caption=f'📥 {filename}')


async def run_interactive_setup(data_dir):
    """Interactive CLI setup for first-time deployment on a mini PC."""
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    config_file = data_dir / 'config.json'
    bot_config_file = data_dir / BOT_CONFIG_NAME

    print('=== Telegram 訊息排行榜機器人 初次設定 ===\n')

    if config_file.is_file():
        cfg = json.loads(config_file.read_text(encoding='utf-8'))
        api_id, api_hash = int(cfg['API_ID']), str(cfg['API_HASH']).strip()
        print(f'已偵測到現有 API 憑證（API_ID={api_id}）。')
    else:
        api_id_str = input('請輸入 Telegram API_ID（從 https://my.telegram.org/apps 取得）: ').strip()
        if not api_id_str.isdecimal():
            raise SystemExit('API_ID 必須是純數字。')
        api_id = int(api_id_str)
        api_hash = getpass.getpass('請輸入 Telegram API_HASH（輸入時不顯示）: ').strip()
        if len(api_hash) != 32 or any(c not in '0123456789abcdefABCDEF' for c in api_hash):
            raise SystemExit('API_HASH 格式錯誤，應為 32 位十六進位字元。')
        config_file.write_text(json.dumps({'API_ID': api_id, 'API_HASH': api_hash}, indent=2), encoding='utf-8')
        try:
            config_file.chmod(0o600)
        except OSError:
            pass

    print('\n[步驟 1/2] 登入你的個人 Telegram 帳號（用於讀取群組歷史與反應數）')
    user_client = TelegramClient(str(data_dir / 'session_name'), api_id, api_hash)
    try:
        await user_client.start()
        me = await user_client.get_me()
        print(f'✅ 個人帳號登入成功：{me.first_name}（User ID: {me.id}）')
    finally:
        await user_client.disconnect()

    print('\n[步驟 2/2] 設定 Telegram Bot Token（請向 @BotFather 申請 /newbot）')
    existing_token = ''
    if bot_config_file.is_file():
        existing_token = json.loads(bot_config_file.read_text(encoding='utf-8')).get('BOT_TOKEN', '')
    prompt = '請貼上 BOT_TOKEN（直接按 Enter 沿用現有設定）: ' if existing_token else '請貼上 BOT_TOKEN: '
    token_input = getpass.getpass(prompt).strip() or existing_token
    token = validate_bot_token(token_input)

    extra = input(f'額外允許使用的 Telegram User ID（可留空，預設僅允許 {me.id}，多個以逗號分隔）: ').strip()
    allowed = {me.id} | parse_user_ids(extra)

    bot_config_file.write_text(
        json.dumps({'BOT_TOKEN': token, 'ALLOWED_USER_IDS': sorted(allowed)}, indent=2),
        encoding='utf-8',
    )
    try:
        bot_config_file.chmod(0o600)
    except OSError:
        pass

    print(f'\n✅ 設定完成！設定檔已儲存至 {bot_config_file}')
    print(f'   允許的使用者 ID：{sorted(allowed)}')
    print('   接下來可執行：python telegram_bot.py')


async def serve_bot(data_dir, web_host='', web_port=PORT):
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    bot_cfg = load_bot_config(data_dir)
    api_id, api_hash = load_api_credentials(data_dir)

    rankings = TelegramRankings(data_dir)
    web_server = EmbeddedWebServer(rankings, host=web_host, port=web_port)
    web_server.start()
    bot_client = TelegramClient(str(data_dir / BOT_SESSION_NAME), api_id, api_hash)
    pid_file = data_dir / 'bot-service.pid'
    pid_file.write_text(str(os.getpid()), encoding='utf-8')

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop_event.set))

    scheduler_task = None
    try:
        await bot_client.start(bot_token=bot_cfg['BOT_TOKEN'])
        bot_me = await bot_client.get_me()
        app = ReactionRankingBot(
            rankings, bot_client, bot_cfg['ALLOWED_USER_IDS'],
            data_dir=data_dir, bot_username=bot_me.username,
            web_url=web_server.remote_url, web_dns_url=web_server.dns_url,
        )
        await app.ensure_owner_allowed()
        app.register_handlers()
        scheduler_task = asyncio.create_task(app.autosync_scheduler_loop())
        log.info(
            '機器人已啟動：@%s（白名單：%s，網頁版：%s）',
            bot_me.username, sorted(app.allowed_user_ids), web_server.base_url or '停用',
        )
        print(f'機器人已啟動：@{bot_me.username}（白名單：{sorted(app.allowed_user_ids)}）', flush=True)

        disconnect_task = asyncio.create_task(bot_client.run_until_disconnected())
        stop_task = asyncio.create_task(stop_event.wait())
        done, pending = await asyncio.wait(
            {disconnect_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    finally:
        web_server.stop()
        if scheduler_task:
            scheduler_task.cancel()
            await asyncio.gather(scheduler_task, return_exceptions=True)
        await bot_client.disconnect()
        try:
            rankings.submit(rankings.disconnect()).result(timeout=15)
        finally:
            rankings.loop.call_soon_threadsafe(rankings.loop.stop)
        pid_file.unlink(missing_ok=True)


def main():
    if os.name != 'nt':
        os.umask(0o077)
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
    )
    parser = argparse.ArgumentParser(description='Telegram 訊息排行榜機器人')
    parser.add_argument('--data-dir', type=Path, default=ROOT, help='設定檔、Session 與快取目錄')
    parser.add_argument('--setup', action='store_true', help='互動式初次設定（登入帳號 + 設定 Bot Token）')
    parser.add_argument('--web-host', default=os.environ.get('TG_WEB_HOST', ''), help='Tailscale 網頁版綁定 IP（預設自動偵測 Tailscale IP）')
    parser.add_argument('--web-port', type=int, default=int(os.environ.get('TG_WEB_PORT', str(PORT))), help='Tailscale 網頁版連接埠（設為 0 可停用）')
    args = parser.parse_args()

    try:
        if args.setup:
            asyncio.run(run_interactive_setup(args.data_dir))
        else:
            asyncio.run(serve_bot(args.data_dir, web_host=args.web_host, web_port=args.web_port))
    except KeyboardInterrupt:
        pass
    except ValueError as exc:
        print(f'設定錯誤：{exc}', file=sys.stderr)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
