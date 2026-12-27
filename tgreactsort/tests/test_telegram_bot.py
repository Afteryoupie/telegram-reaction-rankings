import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest

import telegram_bot as tb


def test_parse_user_ids_and_token_validation():
    assert tb.parse_user_ids(None) == set()
    assert tb.parse_user_ids(12345) == {12345}
    assert tb.parse_user_ids('111, 222, 333') == {111, 222, 333}
    assert tb.parse_user_ids([10, '20']) == {10, 20}

    with pytest.raises(ValueError):
        tb.parse_user_ids('abc')
    with pytest.raises(ValueError):
        tb.parse_user_ids([-5])

    valid = '123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ_123456'
    assert tb.validate_bot_token(f'  {valid}  ') == valid
    with pytest.raises(ValueError):
        tb.validate_bot_token('invalid-token')


def test_load_bot_config_file_and_env(tmp_path, monkeypatch):
    monkeypatch.delenv('TG_BOT_TOKEN', raising=False)
    monkeypatch.delenv('TG_ALLOWED_USER_IDS', raising=False)

    token = '987654321:AAH_valid_token_string_1234567890'
    (tmp_path / 'bot_config.json').write_text(
        json.dumps({'BOT_TOKEN': token, 'ALLOWED_USER_IDS': [42, 99]}),
        encoding='utf-8',
    )
    cfg = tb.load_bot_config(tmp_path)
    assert cfg['BOT_TOKEN'] == token
    assert cfg['ALLOWED_USER_IDS'] == {42, 99}

    env_token = '111111111:BBH_env_override_token_1234567890'
    monkeypatch.setenv('TG_BOT_TOKEN', env_token)
    monkeypatch.setenv('TG_ALLOWED_USER_IDS', '777')
    cfg_env = tb.load_bot_config(tmp_path)
    assert cfg_env['BOT_TOKEN'] == env_token
    assert cfg_env['ALLOWED_USER_IDS'] == {777}


def test_recent_months_wraps_year():
    months = tb.recent_months(4, now=datetime(2026, 2, 15))
    assert months == ['2026-02', '2026-01', '2025-12', '2025-11']


def test_filter_chats_matches_title_and_id():
    chats = [
        {'id': '-1001', 'title': 'Python Taiwan', 'kind': 'group'},
        {'id': '-1002', 'title': 'ASMR Channel', 'kind': 'channel'},
        {'id': '-1003', 'title': '日常閒聊', 'kind': 'group'},
    ]
    assert len(tb.filter_chats(chats, '')) == 3
    assert [c['id'] for c in tb.filter_chats(chats, 'asmr')] == ['-1002']
    assert [c['id'] for c in tb.filter_chats(chats, '-1003')] == ['-1003']


def test_callback_data_under_64_bytes_with_unicode_emojis():
    emojis = ['👍', '❤️‍🔥', 'custom:12345678901234567890', '🎉', '🔥', '😂', '🙏', '😍']
    rows = tb.build_ranking_buttons(
        job_short='abcdef12',
        mode='f',
        emojis=emojis,
        emoji_idx=1,
        page=3,
        total_matches=250,
        chat_idx=12,
    )
    for row in rows:
        for btn in row:
            payload = getattr(btn, 'data', None) or btn.type.data
            assert len(payload) <= 64, f'Callback data exceeded 64 bytes: {payload!r}'


def test_format_ranking_message_escapes_html_and_respects_limit():
    result = {
        'chat': {'id': '-1001', 'title': 'Test <Group> & "Friends"'},
        'month': '2026-12',
        'start_month': '2026-12',
        'months': 1,
        'scanned': 500,
        'reacted': 120,
        'complete': True,
        'cached': False,
        'emojis': ['👍', '❤️'],
    }
    page_data = {
        'matches': 2,
        'highest': 88,
        'messages': [
            {
                'id': 10,
                'date': '2026-12-20 12:00:00',
                'text': '<script>alert("xss")</script> ' + ('很長的訊息內容' * 40),
                'total': 88,
                'link': 'https://t.me/test/10',
                'reactions': {'👍': 50, '❤️': 38},
            },
            {
                'id': 11,
                'date': '2026-12-19 08:30:00',
                'text': '',
                'total': 12,
                'link': 'https://t.me/test/11',
                'reactions': {'👍': 12},
            },
        ],
    }
    rendered = tb.format_ranking_message(result, page_data, '', 0)
    assert '&lt;Group&gt;' in rendered
    assert '&lt;script&gt;' in rendered
    assert '<script>' not in rendered
    assert 'https://t.me/test/10' in rendered
    assert '（無文字內容／媒體訊息）' in rendered
    assert len(rendered) <= tb.MAX_MESSAGE_LEN


def test_bot_whitelist_auto_locks_to_owner():
    class FakeRankings:
        def __init__(self):
            self.account_id = 555666
            self.connected = False

        def submit(self, coro):
            fut = asyncio.get_running_loop().create_future()

            async def runner():
                try:
                    fut.set_result(await coro)
                except Exception as exc:
                    fut.set_exception(exc)

            asyncio.create_task(runner())
            return fut

        async def connect(self):
            self.connected = True

        async def load_dialogs(self):
            return []

    async def scenario():
        bot = tb.ReactionRankingBot(FakeRankings(), bot_client=None, allowed_user_ids=set())
        await bot.ensure_owner_allowed()
        assert bot.is_allowed(555666) is True
        assert bot.is_allowed(999999) is False
        assert bot.is_allowed(None) is False

    asyncio.run(scenario())


def test_bot_callback_flow_with_fake_backend():
    class FakeRankings:
        def __init__(self):
            self.account_id = 1001
            self.started_args = None

        def submit(self, coro):
            fut = asyncio.get_running_loop().create_future()

            async def runner():
                try:
                    fut.set_result(await coro)
                except Exception as exc:
                    fut.set_exception(exc)

            asyncio.create_task(runner())
            return fut

        async def load_dialogs(self):
            return [
                {'id': '-1001', 'title': '開發者群組', 'kind': 'group'},
                {'id': '-1002', 'title': '新聞頻道', 'kind': 'channel'},
            ]

        async def start_job(self, chat_id, month, months, **kwargs):
            self.started_args = (chat_id, month, months, kwargs)
            return {'id': 'abcdef1234567890'}

        async def job_status(self, job_id):
            return {'status': 'done', 'scanned': 10, 'reacted': 2}

        async def export_info(self, job_id, cached=False, live=False):
            return Path('/tmp/unused.sqlite3'), {
                'chat': {'id': '-1001', 'title': '開發者群組'},
                'month': '2026-12',
                'start_month': '2026-12',
                'months': 1,
                'scanned': 10,
                'reacted': 2,
                'complete': True,
                'cached': False,
                'emojis': ['👍'],
            }

        async def get_page(self, job_id, emoji, offset, cached=False, live=False, keyword=''):
            return {
                'matches': 1,
                'highest': 5,
                'messages': [
                    {
                        'id': 1,
                        'date': '2026-12-20',
                        'text': 'Hello ranking',
                        'total': 5,
                        'link': 'https://t.me/dev/1',
                        'reactions': {'👍': 5},
                    }
                ],
            }

    class FakeEvent:
        def __init__(self):
            self.answers = []
            self.edits = []

        async def answer(self, text=None, alert=False):
            self.answers.append((text, alert))

        async def edit(self, text, **kwargs):
            self.edits.append((text, kwargs))

    async def scenario():
        backend = FakeRankings()
        bot = tb.ReactionRankingBot(backend, bot_client=None, allowed_user_ids={1001})
        state = bot.state_for(1001)
        await bot.load_chats(state, force=True)

        ev = FakeEvent()
        await bot._handle_callback(ev, state, 'c:0')
        assert '開發者群組' in ev.edits[-1][0]

        await bot._handle_callback(ev, state, 'm:0:2026-12:1')
        assert backend.started_args[:3] == ('-1001', '2026-12', 1)
        assert backend.started_args[3]['refresh_closed'] is False
        assert backend.started_args[3]['cache_only'] is False
        assert state.active_watcher is not None
        await state.active_watcher
        assert 'Hello ranking' in ev.edits[-1][0]
        assert 'https://t.me/dev/1' in ev.edits[-1][0]

    asyncio.run(scenario())


def test_format_resume_at_and_progress_text():
    now = 1798047200.0
    until = now + 252.0  # 4 min 12 sec
    formatted = tb.format_resume_at(until, now=now)
    assert '4 分 12 秒' in formatted
    assert str(until) not in formatted

    text = tb.format_progress_text(
        'Test Chat', '2026-12', 12,
        {'status': 'waiting', 'resume_at': until, 'flood_streak': 5, 'scanned': 100, 'reacted': 20, 'cache_count': 80, 'new': 20},
        now=now,
    )
    assert '第 5 次冷卻' in text
    assert '4 分 12 秒' in text
    assert '快取 80' in text


def test_favorites_pinning_and_busy_fallback(tmp_path):
    chats = [
        {'id': '-1001', 'title': 'Alpha', 'kind': 'group'},
        {'id': '-1002', 'title': 'Beta', 'kind': 'channel'},
        {'id': '-1003', 'title': 'Gamma', 'kind': 'group'},
        {'id': '-1004', 'title': 'Delta', 'kind': 'channel'},
    ]
    tb.save_dialogs_cache(tmp_path, chats)
    tb.save_favorites(tmp_path, ['-1003'])

    class BusyRankings:
        account_id = 1001
        data_dir = tmp_path
        cache_dir = tmp_path / 'history-cache'

        def is_busy(self):
            return True

        def cached_chat_months(self):
            return {
                '-1002': ['2026-12'],
                '-1004': ['2026-10', '2026-11', '2026-12'],
            }

        def submit(self, coro):
            raise AssertionError('Should not call Telegram while busy when dialogs_cache exists')

    async def scenario():
        bot = tb.ReactionRankingBot(BusyRankings(), bot_client=None, allowed_user_ids={1001}, data_dir=tmp_path)
        state = bot.state_for(1001)
        loaded, used_cache = await bot.load_chats(state, force=True)
        assert used_cache is True
        # Order: pinned favorite (-1003) -> cached by month count desc (-1004, -1002) -> uncached (-1001)
        assert [c['id'] for c in loaded] == ['-1003', '-1004', '-1002', '-1001']

        status_text, _ = await bot.build_status_message(state)
        assert '本機快取：2 個群組／頻道（4 個月' in status_text

    asyncio.run(scenario())


def test_smart_sync_skips_old_closed_month(tmp_path):
    from datetime import timezone
    from monthly_cache import MonthSync
    from ranking_store import create_store, save_metadata

    path = tmp_path / '2026-07-test.sqlite3'
    start = datetime(2026, 7, 1, tzinfo=timezone.utc)
    end = datetime(2026, 8, 1, tzinfo=timezone.utc)
    db = create_store(path)
    meta = {
        'start': start.isoformat(),
        'end': end.isoformat(),
        'high_water': '100',
        'history_through': '2026-08-05T00:00:00+00:00',
        'synced_at': '2026-08-05T00:00:00+00:00',
        'scanned': '50',
    }
    save_metadata(db, meta)
    db.commit()
    db.close()

    sync = MonthSync(client=None, entity=None, chat_id='-1001', emoji_cache={}, job={'new': 0, 'checked': 0, 'changed': 0})
    result = asyncio.run(sync.sync(path, start, end, meta, refresh_closed=False))
    assert result['scanned'] == '50'


def test_keyword_filter_and_cross_chat_top(tmp_path):
    from ranking_store import create_store, cross_chat_top, csv_chunks, ranking_page, save_metadata, store_message

    db1_path = tmp_path / 'chat1.sqlite3'
    db1 = create_store(db1_path)
    store_message(db1, {
        'id': 1, 'date': '2026-12-10T10:00:00+00:00', 'text': 'Python async guide',
        'total': 50, 'link': 'https://t.me/c1/1', 'reactions': {'👍': 40, '🔥': 10},
    })
    store_message(db1, {
        'id': 2, 'date': '2026-12-11T10:00:00+00:00', 'text': 'Lunch photo',
        'total': 80, 'link': 'https://t.me/c1/2', 'reactions': {'👍': 80},
    })
    save_metadata(db1, {'scanned': '100'})
    db1.commit()
    db1.close()

    db2_path = tmp_path / 'chat2.sqlite3'
    db2 = create_store(db2_path)
    store_message(db2, {
        'id': 9, 'date': '2026-12-12T10:00:00+00:00', 'text': 'Best PYTHON tip',
        'total': 120, 'link': 'https://t.me/c2/9', 'reactions': {'🔥': 120},
    })
    save_metadata(db2, {'scanned': '60'})
    db2.commit()
    db2.close()

    # Keyword filter in ranking_page (case-insensitive)
    page = ranking_page(db1_path, '', 0, 10, keyword='python')
    assert page['matches'] == 1
    assert page['messages'][0]['id'] == 1

    # Keyword filter in emoji mode
    page_emoji = ranking_page(db1_path, '🔥', 0, 10, keyword='async')
    assert page_emoji['matches'] == 1
    assert page_emoji['highest'] == 10

    # Keyword filter in CSV export
    csv_text = b''.join(csv_chunks(db1_path, '', keyword='python')).decode('utf-8-sig')
    assert 'Python async guide' in csv_text
    assert 'Lunch photo' not in csv_text

    # Cross-chat top ranking
    top = cross_chat_top([
        ('-1001', 'Chat One', [db1_path]),
        ('-1002', 'Chat Two', [db2_path]),
    ], offset=0, size=10)
    assert top['chats_used'] == 2
    assert top['scanned'] == 160
    assert top['matches'] == 3
    assert [m['total'] for m in top['messages']] == [120, 80, 50]
    assert top['messages'][0]['chat_title'] == 'Chat Two'


def test_pagination_without_fast_jump_and_autosync_prefs(tmp_path):
    rows = tb.build_ranking_buttons(
        job_short='abcdef12', mode='f', emojis=['👍'], emoji_idx=-1,
        page=6, total_matches=200, chat_idx=0, page_size=10, keyword='test',
    )
    all_data = [getattr(b, 'data', None) or b.type.data for row in rows for b in row]
    assert b'v:abcdef12:f:-1:5' in all_data    # prev page
    assert b'v:abcdef12:f:-1:7' in all_data    # next page
    assert b'v:abcdef12:f:-1:1' not in all_data   # -5 jump removed
    assert b'v:abcdef12:f:-1:11' not in all_data  # +5 jump removed
    assert b'kwc:abcdef12:f:-1' in all_data    # clear keyword button
    assert all(len(d) <= 64 for d in all_data)

    top_rows = tb.build_cross_chat_top_buttons(
        month='2026-12', months=1, page=6, total_matches=200, emojis=['👍'],
    )
    top_nav_texts = [b.text for b in top_rows[0]]
    assert '⏪ -5' not in top_nav_texts and '+5 ⏩' not in top_nav_texts
    assert '◀️ 上一頁' in top_nav_texts and '下一頁 ▶️' in top_nav_texts

    # Auto-sync prefs toggle & time persistence
    class DummyRankings:
        account_id = 1001
        data_dir = tmp_path
        cache_dir = tmp_path / 'history-cache'
        def cached_chat_details(self):
            return {'-1001': {'months': ['2026-12'], 'bytes': 2048}}

    bot = tb.ReactionRankingBot(DummyRankings(), bot_client=None, allowed_user_ids={1001}, data_dir=tmp_path)
    text, buttons = bot.build_autosync_message()
    assert '04:00' in text
    assert '已開啟' in text
    for row in buttons:
        for b in row:
            assert len(getattr(b, 'data', None) or b.type.data) <= 64

    # Cache overview formatting
    cache_text, cache_buttons = asyncio.run(bot.build_cache_overview(bot.state_for(1001)))
    assert '本機快取總覽' in cache_text
    assert '2 KB' in cache_text
    assert len(cache_buttons) >= 2


def test_cross_chat_emoji_filter_darkhorse_and_digest_window(tmp_path):
    from ranking_store import create_store, cross_chat_csv_chunks, cross_chat_top, save_metadata, store_message

    # Mega channel: baseline posts around ~400 reactions, one slightly above-average 500-reaction post
    mega_path = tmp_path / 'mega.sqlite3'
    mega_db = create_store(mega_path)
    for idx in range(1, 6):
        store_message(mega_db, {
            'id': idx, 'date': f'2026-12-1{idx}T10:00:00+00:00', 'text': f'Mega routine {idx}',
            'total': 400, 'link': f'https://t.me/mega/{idx}', 'reactions': {'👍': 380, '😂': 20},
        })
    store_message(mega_db, {
        'id': 99, 'date': '2026-12-23T10:00:00+00:00', 'text': 'Mega normal top',
        'total': 500, 'link': 'https://t.me/mega/99', 'reactions': {'👍': 490, '😂': 10},
    })
    save_metadata(mega_db, {'scanned': '600'})
    mega_db.commit()
    mega_db.close()

    # Boutique small channel: baseline posts around ~15 reactions, one 150-reaction breakout gem!
    small_path = tmp_path / 'small.sqlite3'
    small_db = create_store(small_path)
    for idx in range(1, 6):
        store_message(small_db, {
            'id': idx, 'date': f'2026-12-1{idx}T10:00:00+00:00', 'text': f'Small normal {idx}',
            'total': 15, 'link': f'https://t.me/small/{idx}', 'reactions': {'👍': 10, '🔥': 5},
        })
    store_message(small_db, {
        'id': 77, 'date': '2026-12-23T12:00:00+00:00', 'text': 'Small breakout gem',
        'total': 150, 'link': 'https://t.me/small/77', 'reactions': {'🔥': 120, '😂': 30},
    })
    save_metadata(small_db, {'scanned': '100'})
    small_db.commit()
    small_db.close()

    # Tiny dead channel: 1-reaction baseline and 4-reaction post (must NOT beat real darkhorse gem)
    tiny_path = tmp_path / 'tiny.sqlite3'
    tiny_db = create_store(tiny_path)
    store_message(tiny_db, {
        'id': 1, 'date': '2026-12-20T10:00:00+00:00', 'text': 'Tiny baseline',
        'total': 1, 'link': 'https://t.me/tiny/1', 'reactions': {'👍': 1},
    })
    store_message(tiny_db, {
        'id': 2, 'date': '2026-12-23T11:00:00+00:00', 'text': 'Tiny 4 likes',
        'total': 4, 'link': 'https://t.me/tiny/2', 'reactions': {'👍': 4},
    })
    save_metadata(tiny_db, {'scanned': '10'})
    tiny_db.commit()
    tiny_db.close()

    stores = [
        ('-1001', 'Mega Channel', [mega_path]),
        ('-1002', 'Boutique Channel', [small_path]),
        ('-1003', 'Tiny Group', [tiny_path]),
    ]

    # 1. Default hot mode: Mega 500 wins
    hot = cross_chat_top(stores, sort_mode='hot')
    assert hot['messages'][0]['text'] == 'Mega normal top'
    assert '👍' in hot['emojis'] and '😂' in hot['emojis'] and '🔥' in hot['emojis']

    # 2. Darkhorse mode: Boutique 150 (~4x-10x smoothed) beats Mega 500 (~1.2x) AND Tiny 4!
    dh = cross_chat_top(stores, sort_mode='darkhorse')
    assert dh['messages'][0]['text'] == 'Small breakout gem'
    assert dh['messages'][0]['ratio'] > 3.5

    # 3. Cross-chat emoji filter: filter by '😂' -> Small breakout gem has 30 😂 vs Mega's 20 😂!
    laugh = cross_chat_top(stores, emoji='😂', sort_mode='hot')
    assert laugh['messages'][0]['text'] == 'Small breakout gem'
    assert laugh['messages'][0]['score'] == 30

    # 4. Date window filter (for /digest): only posts >= 2026-12-22
    recent = cross_chat_top(stores, min_date_iso='2026-12-22T00:00:00+00:00')
    assert {m['text'] for m in recent['messages']} == {'Mega normal top', 'Small breakout gem', 'Tiny 4 likes'}

    # 5. Cross-chat CSV export
    csv_out = b''.join(cross_chat_csv_chunks(stores, emoji='😂', sort_mode='hot')).decode('utf-8-sig')
    assert '群均倍數' in csv_out
    assert 'Small breakout gem' in csv_out


def test_preview_buttons_digest_callbacks_and_protected_fallback(tmp_path):
    # Check 64-byte callback limit on expanded preview keyboards (both single-chat and cross-chat /top)
    r_btns = tb.build_ranking_buttons(
        job_short='abcdef12', mode='f', emojis=['👍', '🔥'], emoji_idx=0,
        page=12, total_matches=300, chat_idx=3, show_preview=True, shown_count=10,
    )
    t_btns = tb.build_cross_chat_top_buttons(
        month='2026-12', months=12, page=12, total_matches=300,
        emojis=['👍', '🔥', '😂', '❤️'], emoji_idx=2, sort_mode='darkhorse',
        scope='favorites', keyword='python', show_preview=True, shown_count=10,
    )
    for rows in (r_btns, t_btns):
        for row in rows:
            for btn in row:
                payload = getattr(btn, 'data', None) or btn.type.data
                assert len(payload) <= 64, f'Callback too long: {payload!r}'

    # Verify /digest callback toggles & protected media preview fallback
    class FakeBotClient:
        def __init__(self):
            self.sent_messages = []
            self.sent_files = []

        async def send_message(self, chat_id, text, **kwargs):
            self.sent_messages.append((chat_id, text, kwargs))

        async def send_file(self, chat_id, buf, **kwargs):
            self.sent_files.append((chat_id, buf.name, buf.read(), kwargs))

    class FakeRankings:
        account_id = 1001
        data_dir = tmp_path
        cache_dir = tmp_path / 'history-cache'

        def cached_chat_details(self):
            return {}

        def submit(self, coro):
            fut = asyncio.get_running_loop().create_future()

            async def runner():
                try:
                    fut.set_result(await coro)
                except Exception as exc:
                    fut.set_exception(exc)

            asyncio.create_task(runner())
            return fut

    class FakeEvent:
        chat_id = 1001
        def __init__(self):
            self.edits = []
            self.answers = []
        async def answer(self, text=None, alert=False):
            self.answers.append((text, alert))
        async def edit(self, text, **kwargs):
            self.edits.append((text, kwargs))

    async def scenario():
        fake_bot = FakeBotClient()
        bot = tb.ReactionRankingBot(
            FakeRankings(), bot_client=fake_bot, allowed_user_ids={1001},
            data_dir=tmp_path, bot_username='tgreactsort_bot',
        )
        state = bot.state_for(1001)
        ev = FakeEvent()

        # Toggle digest settings
        await bot._handle_callback(ev, state, 'dg:freq:daily')
        await bot._handle_callback(ev, state, 'dg:mode:darkhorse')
        await bot._handle_callback(ev, state, 'dg:scope:favorites')
        await bot._handle_callback(ev, state, 'dg:hour:9')
        saved = tb.load_prefs(tmp_path)['digest']
        assert saved['frequency'] == 'daily'
        assert saved['mode'] == 'darkhorse'
        assert saved['scope'] == 'favorites'
        assert saved['hour'] == 9

        # Mock protected-channel fallback in _forward_or_copy_from_user
        async def fake_copy(source_chat_id, message_id):
            return {'forwarded': False, 'media_bytes': b'FAKE_JPEG_BYTES', 'filename': 'post_42.jpg', 'text': 'Protected caption'}

        bot._forward_or_copy_from_user = fake_copy
        await bot.preview_ranked_item(1001, '-10099', 'Private Channel', {'id': 42, 'score': 88, 'link': 'https://t.me/c/99/42'}, 1)
        assert bot.suppress_forward_until > 0
        assert len(fake_bot.sent_messages) == 1
        assert '第 1 名預覽' in fake_bot.sent_messages[0][1]
        assert len(fake_bot.sent_files) == 1
        assert fake_bot.sent_files[0][1] == 'post_42.jpg'
        assert fake_bot.sent_files[0][2] == b'FAKE_JPEG_BYTES'

    asyncio.run(scenario())


def test_tailscale_web_security_and_deep_links(tmp_path):
    import socket
    import urllib.error
    import urllib.request
    from tailscale_web import (
        EmbeddedWebServer,
        build_web_deep_link,
        is_tailscale_or_loopback_ip,
    )

    assert is_tailscale_or_loopback_ip('100.120.136.74') is True
    assert is_tailscale_or_loopback_ip('100.64.0.1') is True
    assert is_tailscale_or_loopback_ip('127.0.0.1') is True
    assert is_tailscale_or_loopback_ip('fd7a:115c:a1e0::1') is True
    assert is_tailscale_or_loopback_ip('192.168.1.50') is False
    assert is_tailscale_or_loopback_ip('10.0.0.5') is False
    assert is_tailscale_or_loopback_ip('100.128.0.1') is False
    assert is_tailscale_or_loopback_ip('8.8.8.8') is False

    deep = build_web_deep_link('http://100.120.136.74:18765/', chat_id='-1001688', month='2026-12', months=6, emoji='🔥')
    assert deep.startswith('http://100.120.136.74:18765/?')
    assert 'chat=-1001688' in deep and 'month=2026-12' in deep and 'months=6' in deep

    # Verify Bot /web message & URL button
    class BusyRankings:
        account_id = 1001
        data_dir = tmp_path
        cache_dir = tmp_path / 'history-cache'
        dialogs = {}
        def is_busy(self):
            return True
        def cached_chat_details(self):
            return {}

    tb.save_dialogs_cache(tmp_path, [{'id': '-1001', 'title': 'Cached Group', 'kind': 'group'}])
    bot = tb.ReactionRankingBot(
        BusyRankings(), bot_client=None, allowed_user_ids={1001},
        data_dir=tmp_path, web_url='http://100.120.136.74:18765/',
        web_dns_url='http://ntd500.tail14f45f.ts.net:18765/',
    )
    web_txt, web_btns = bot.build_web_message()
    assert 'http://100.120.136.74:18765/' in web_txt
    assert 'ntd500.tail14f45f.ts.net' in web_txt
    assert len(web_btns) == 2

    # Spin up embedded server on an unused local port and verify HTML + non-blocking /api/chats + Host guard
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]

    srv = EmbeddedWebServer(BusyRankings(), host='127.0.0.1', port=port)
    assert srv.start() is True
    assert srv.remote_url == ''  # Loopback must not emit external URL buttons
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/', timeout=3) as resp:
            assert resp.status == 200
            assert 'Telegram 訊息排行榜' in resp.read().decode('utf-8')
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/chats', timeout=3) as resp:
            chats = json.loads(resp.read().decode('utf-8'))
            assert chats == [{'id': '-1001', 'title': 'Cached Group', 'kind': 'group'}]

        bad_req = urllib.request.Request(f'http://127.0.0.1:{port}/', headers={'Host': 'evil.example.com'})
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(bad_req, timeout=3)
        assert exc_info.value.code == 403
    finally:
        srv.stop()






@pytest.mark.parametrize('freq,hours', [('daily', 24), ('weekly', 168)])
def test_quick_report_strict_window(monkeypatch, freq, hours):
    from unittest.mock import Mock

    bot = object.__new__(tb.ReactionRankingBot)
    bot.digest = {'mode': 'darkhorse', 'scope': 'favorites'}
    bot._collect_chat_stores = Mock(return_value=[('1', 'chat', [])])
    query = Mock(return_value={'matches': 0, 'messages': []})
    monkeypatch.setattr(tb, 'cross_chat_top', query)
    now = datetime.fromisoformat('2026-01-01T04:00:00+00:00')
    text, buttons = asyncio.run(bot.build_digest_report(now, quick=freq, keyword='<台灣>'))
    cutoff = now - tb.timedelta(hours=hours)
    assert bot._collect_chat_stores.call_args.kwargs == {'scope': 'all', 'since': cutoff}
    query.assert_called_once_with(bot._collect_chat_stores.return_value, 0, tb.ITEMS_PER_PAGE,
                                  '<台灣>', '', 'hot', cutoff.isoformat())
    assert '&lt;台灣&gt;' in text and '48 小時' not in text and buttons is None


def test_only_successful_scheduled_digest_marks_sent():
    from unittest.mock import AsyncMock, Mock

    bot = object.__new__(tb.ReactionRankingBot)
    bot.allowed_user_ids = {42}
    bot.bot = AsyncMock()
    bot.digest = {'last_sent': ''}
    bot.build_digest_report = AsyncMock(return_value=('report', []))
    bot._save_prefs = Mock()
    asyncio.run(bot.send_digest_now(dest_chat_id=42))
    bot.bot.send_message.side_effect = RuntimeError('offline')
    with pytest.raises(RuntimeError):
        asyncio.run(bot.send_digest_now())
    assert not bot.digest['last_sent']
    bot._save_prefs.assert_not_called()
    bot.bot.send_message.side_effect = None
    asyncio.run(bot.send_digest_now())
    assert bot.digest['last_sent']
    bot._save_prefs.assert_called_once()
