import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

from telethon.errors import FloodWaitError
from telethon.tl.types import ReactionEmoji

import monthly_server
import flood_cooldown
from flood_cooldown import FloodCooldown
from monthly_server import TelegramRankings, month_bounds
from ranking_store import ranking_page


def test_official_wait_and_adaptive_backoff_persist(monkeypatch, tmp_path):
    now = [1000.0]
    monkeypatch.setattr(flood_cooldown.time, 'time', lambda: now[0])
    path = tmp_path / 'cooldown.json'
    state = FloodCooldown(path)
    assert state.record(30) - now[0] == 32
    now[0] += 32
    resumed = FloodCooldown(path)
    assert resumed.streak == 1
    assert resumed.record(30) - now[0] == 62
    now[0] += 62
    assert resumed.record(30) - now[0] == 122
    now[0] += 122
    assert resumed.record(500) - now[0] == 502
    assert FloodCooldown(path).remaining() == 502
    now[0] += 700
    assert FloodCooldown(path).record(9) - now[0] == 11


def test_partial_ranking_visible_while_flood_waiting_and_after_cancel(monkeypatch, tmp_path):
    monkeypatch.setattr(monthly_server, 'chat_info', lambda _: {'id': '-1000000000123', 'title': 'Test live', 'kind': 'channel'})
    async def run():
        class SlowClient:
            async def iter_messages(self, entity, **kwargs):
                yield SimpleNamespace(id=4, date=datetime(2024, 2, 15, tzinfo=timezone.utc), text='first visible',
                                      reactions=SimpleNamespace(results=[SimpleNamespace(reaction=ReactionEmoji('❤'), count=3)]))
                raise FloodWaitError(request=None, capture=30)
        rankings = object.__new__(TelegramRankings)
        rankings.client = SlowClient()
        rankings.lock = asyncio.Lock()
        rankings.emoji_cache = {}
        rankings.cache_dir = tmp_path / 'cache'
        rankings.account_id = 123
        async def connect(): pass
        rankings.connect = connect
        job = {'status': 'queued', 'scanned': 0, 'reacted': 0, 'cache_count': 0, 'new': 0, 'checked': 0, 'changed': 0,
               'db_path': tmp_path / 'live.sqlite3', 'cached_path': tmp_path / 'cached.sqlite3'}
        rankings.jobs = {'id': job}
        dialog = SimpleNamespace(entity=SimpleNamespace(id=123, username=None))
        task = asyncio.create_task(rankings.fetch_month(job, dialog, '2024-02', 1, month_bounds('2024-02')))
        job['task'] = task
        for _ in range(100):
            if job['status'] == 'waiting': break
            await asyncio.sleep(.01)
        assert job['status'] == 'waiting'
        assert job['live_result']['scanned'] == 1
        assert job['live_result']['reacted'] == 1
        assert not job['live_result']['complete']
        page = await rankings.get_page('id', '❤', 0, live=True)
        assert page['highest'] == 3 and page['messages'][0]['text'] == 'first visible'
        await rankings.cancel_job('id')
        await asyncio.gather(task, return_exceptions=True)
        assert job['status'] == 'cancelled'
        assert ranking_page(job['db_path'], '❤', 0, 20)['matches'] == 1
        assert FloodCooldown(rankings.cache_dir / '123' / 'flood-cooldown.json').remaining() > 25
    asyncio.run(run())
