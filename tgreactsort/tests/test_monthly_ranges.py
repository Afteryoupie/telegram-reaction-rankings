import asyncio
import csv
import io
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from telethon import functions, types
from telethon.tl.types import ReactionEmoji
from telethon.errors import FloodWaitError

import monthly_server
from monthly_server import TelegramRankings, month_bounds
from ranking_store import ranking_page, csv_chunks
from monthly_cache import cache_path, valid_metadata


@pytest.mark.parametrize(('months', 'start'), [(1, '2024-02-01'), (6, '2023-09-01'), (12, '2023-03-01')])
def test_month_range_is_inclusive_and_crosses_year(months, start):
    left, right = month_bounds('2024-02', months)
    assert left.astimezone().date().isoformat() == start
    assert right.astimezone().date().isoformat() == '2024-03-01'


@pytest.mark.parametrize('months', [-1, 2, 13, True, '6'])
def test_unsupported_period_is_rejected(months):
    with pytest.raises(ValueError):
        month_bounds('2024-02', months)


def message(message_id, date, text='test', count=None):
    count = message_id if count is None else count
    return SimpleNamespace(id=message_id, peer_id=types.PeerChannel(123), date=datetime.fromisoformat(date).replace(tzinfo=timezone.utc), text=text,
                           reactions=SimpleNamespace(results=[SimpleNamespace(reaction=ReactionEmoji('❤'), count=count)] if count else []))


class FakeClient:
    def __init__(self, factory, flood=False):
        self.factory = factory
        self.flood = flood
        self.offsets = []
        self.history = []
        self.reaction_ids = []
        self.full_ids = []

    async def iter_messages(self, _entity, **kwargs):
        assert kwargs['wait_time'] == 1
        assert kwargs['limit'] is None
        offset = kwargs['offset_id']
        self.offsets.append(offset)
        self.history.append(kwargs)
        for item in self.factory():
            if (offset and item.id >= offset) or item.id <= kwargs.get('min_id', 0) or item.date >= kwargs['offset_date']:
                continue
            yield item
            if self.flood:
                self.flood = False
                raise FloodWaitError(request=None, capture=42)

    async def get_input_entity(self, entity):
        return entity

    async def __call__(self, request):
        if isinstance(request, functions.channels.GetMessagesRequest):
            ids = [item.id for item in request.id]
            self.full_ids.extend(ids)
            return SimpleNamespace(messages=[item for item in self.factory() if item.id in ids])
        self.reaction_ids.extend(request.id)
        return SimpleNamespace(updates=[types.UpdateMessageReactions(peer=types.PeerChannel(123), msg_id=item.id, reactions=item.reactions) for item in self.factory() if item.id in request.id and item.reactions.results])

    async def get_messages(self, entity, ids):
        self.full_ids.extend(ids)
        by_id = {item.id: item for item in self.factory()}
        return [by_id.get(mid) for mid in ids]


def query(monkeypatch, tmp_path, factory, flood=False, month='2024-02', months=1, tag='ranking'):
    monkeypatch.setattr(monthly_server, 'chat_info', lambda _: {'id': '-1000000000123', 'title': 'Test', 'kind': 'channel'})
    job = {'status': 'queued', 'scanned': 0, 'reacted': 0, 'cache_count': 0, 'new': 0, 'checked': 0, 'changed': 0, 'db_path': tmp_path / f'{tag}.sqlite3', 'cached_path': tmp_path / f'{tag}-cached.sqlite3'}
    client = FakeClient(factory, flood)
    async def run():
        rankings = object.__new__(TelegramRankings)
        rankings.client = client
        rankings.lock = asyncio.Lock()
        rankings.emoji_cache = {}
        rankings.cache_dir = tmp_path / "persistent"
        rankings.account_id = 123
        async def connect():
            pass
        rankings.connect = connect
        dialog = SimpleNamespace(entity=SimpleNamespace(id=123, username=None))
        await rankings.fetch_month(job, dialog, month, months, month_bounds(month, months))
        assert job['status'] == 'done'
    asyncio.run(run())
    return job['result'], job['db_path'], client


def test_scans_all_months_and_returns_ranked_messages(monkeypatch, tmp_path):
    messages = [message(3, '2024-02-20'), message(2, '2023-09-15'), message(1, '2023-08-30')]
    result, path, _ = query(monkeypatch, tmp_path, lambda: iter(messages), months=6)
    assert result['complete'] is True
    assert result['scanned'] == 2
    assert [row['id'] for row in ranking_page(path, '❤', 0, 20)['messages']] == [3, 2]
    assert result['start_month'] == '2023-09'


def test_full_scan_exceeds_previous_message_and_size_limits(monkeypatch, tmp_path):
    def factory():
        return (message(i, '2024-02-20', text='x' * 700) for i in range(30_005, 0, -1))
    result, path, _ = query(monkeypatch, tmp_path, factory)
    assert result['scanned'] == 30_005
    assert result['complete'] is True
    assert path.stat().st_size > 16 * 1024 * 1024
    assert 'messages' not in result
    first = ranking_page(path, '❤', 0, 20)
    second = ranking_page(path, '❤', 20, 20)
    assert first['matches'] == 30_005
    assert first['highest'] == 30_005
    assert first['messages'][0]['id'] == 30_005
    assert second['messages'][0]['id'] == 29_985


def test_flood_wait_resumes_at_last_processed_message(monkeypatch, tmp_path):
    original_sleep = asyncio.sleep
    delays = []
    async def sleep(seconds):
        delays.append(seconds)
        await original_sleep(0)
    monkeypatch.setattr(monthly_server.asyncio, 'sleep', sleep)
    items = [message(3, '2024-02-20'), message(2, '2024-01-20'), message(1, '2023-09-15')]
    result, path, client = query(monkeypatch, tmp_path, lambda: iter(items), flood=True, months=6)
    assert result['scanned'] == 3
    assert any(offset != 0 for offset in client.offsets)
    assert any(43 <= seconds <= 44 for seconds in delays)
    assert [row['id'] for row in ranking_page(path, '❤', 0, 20)['messages']] == [3, 2, 1]


def test_csv_stream_exports_entire_filtered_ranking(monkeypatch, tmp_path):
    messages = [message(i, '2024-02-20', text='=test') for i in range(25, 0, -1)]
    result, path, _ = query(monkeypatch, tmp_path, lambda: iter(messages))
    chunks = b''.join(csv_chunks(path, '❤')).decode('utf-8-sig')
    rows = list(csv.reader(io.StringIO(chunks)))
    assert len(rows) == result['reacted'] + 1
    assert rows[1][0] == '1'
    assert rows[1][2] == '25'
    assert rows[1][5] == "'=test"
    assert rows[-1][0] == '25'


def test_cancel_queued_job_marks_cancelled():
    async def run():
        rankings = object.__new__(TelegramRankings)
        task = asyncio.create_task(asyncio.sleep(30))
        rankings.jobs = {'test': {'status': 'queued', 'task': task}}
        await rankings.cancel_job('test')
        assert rankings.jobs['test']['status'] == 'cancelled'
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(run())


def test_repeat_current_month_only_downloads_new_history_and_refreshes_old_reactions(monkeypatch, tmp_path):
    current = datetime.now().astimezone().strftime('%Y-%m')
    date = current + '-01T12:00:00'
    initial = [message(3, date, count=3), message(2, date, count=0), message(1, date, count=5)]
    first, _, _ = query(monkeypatch, tmp_path, lambda: iter(initial), month=current, tag='first')
    assert first['new'] == 3
    assert first['cache_count'] == 0
    updated = [message(4, date, count=7), message(3, date, count=0), message(2, date, count=4)]
    second, path, client = query(monkeypatch, tmp_path, lambda: iter(updated), month=current, tag='second')
    assert second['cache_count'] == 3
    assert second['new'] == 1
    assert second['checked'] == 3
    assert second['changed'] == 3
    assert client.history[0]['min_id'] == 3
    assert sorted(client.reaction_ids) == [1, 2, 3]
    assert sorted(client.full_ids) == [1, 3]
    assert second['scanned'] == 3
    assert [row['id'] for row in ranking_page(path, '❤', 0, 20)['messages']] == [4, 2]
    cached = ranking_page(tmp_path / 'second-cached.sqlite3', '❤', 0, 20)
    assert [row['id'] for row in cached['messages']] == [1, 3]


def test_closed_month_reused_in_overlapping_range(monkeypatch, tmp_path):
    items = [message(3, '2024-02-20'), message(2, '2023-12-15'), message(1, '2023-09-15')]
    first, _, _ = query(monkeypatch, tmp_path, lambda: iter(items), tag='first')
    second, path, client = query(monkeypatch, tmp_path, lambda: iter(items), months=6, tag='second')
    assert first['new'] == 1
    assert second['cache_count'] == 1
    assert second['new'] == 2
    assert second['checked'] == 1
    assert second['scanned'] == 3
    assert len(client.history) == 5
    assert [row['id'] for row in ranking_page(path, '❤', 0, 20)['messages']] == [3, 2, 1]


def test_cancelled_update_preserves_persistent_month(monkeypatch, tmp_path):
    from monthly_cache import MonthSync
    current = datetime.now().astimezone().strftime('%Y-%m')
    date = current + '-01T12:00:00'
    items = [message(2, date, count=5), message(1, date, count=0)]
    first, _, _ = query(monkeypatch, tmp_path, lambda: iter(items), month=current, tag='first')
    start, end = month_bounds(current)
    persistent = cache_path(tmp_path / 'persistent', 123, '-1000000000123', start, end)
    before = persistent.read_bytes()
    metadata = valid_metadata(persistent, start, end)
    assert first['scanned'] == 2
    async def run():
        class SlowClient(FakeClient):
            async def __call__(self, request):
                await asyncio.sleep(30)
        sync = MonthSync(SlowClient(lambda: iter(items)), SimpleNamespace(id=123, username=None), '-1000000000123', {}, {'new': 0, 'checked': 0, 'changed': 0})
        task = asyncio.create_task(sync.sync(persistent, start, end, metadata))
        await asyncio.sleep(.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(run())
    assert persistent.read_bytes() == before
    assert valid_metadata(persistent, start, end) == metadata


def test_large_cache_uses_batched_message_ids_and_only_changes_reactions(monkeypatch, tmp_path):
    items = [message(i, '2024-02-20', text='cached content') for i in range(241, 0, -1)]
    query(monkeypatch, tmp_path, lambda: iter(items), tag='first')
    updated = [message(i, '2024-02-20', text='server content', count=1) for i in range(241, 0, -1)]
    result, path, client = query(monkeypatch, tmp_path, lambda: iter(updated), tag='second')
    assert result['cache_count'] == 241 and result['new'] == 0
    assert result['checked'] == 241 and len(client.full_ids) == 241
    assert not client.history and not client.reaction_ids
    page = ranking_page(path, '❤', 0, 20)
    assert page['highest'] == 1 and page['messages'][0]['text'] == 'cached content'
