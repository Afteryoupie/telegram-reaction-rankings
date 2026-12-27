"""Incremental per-account, per-chat, per-calendar-month history and reaction cache."""
import asyncio
import hashlib
import json
import shutil
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from telethon import functions, types, utils
from telethon.errors import FloodWaitError, FloodPremiumWaitError, MsgIdInvalidError
from telethon.tl.types import Chat

from reaction_utils import _message_link, _reaction_label
from flood_cooldown import FloodCooldown
from ranking_store import create_store, delete_message, load_metadata, replace_reactions, save_metadata, store_message

REACTION_BATCH = 100  # The reaction-only RPC returned at most 100 updates in live testing.
MESSAGE_BATCH = 200  # Verified with channels.getMessages on the live account.


def month_segments(start, end):
    local = start.astimezone().replace(tzinfo=None)
    while local.astimezone(timezone.utc) < end:
        next_local = datetime(local.year + (local.month == 12), local.month % 12 + 1, 1)
        yield local.astimezone(timezone.utc), next_local.astimezone(timezone.utc)
        local = next_local


def cache_path(cache_dir, account_id, chat_id, start, end):
    # UTC boundaries are included so changing the Mac's timezone cannot reuse an incorrect range.
    key = hashlib.sha256(f'{start.isoformat()}|{end.isoformat()}'.encode()).hexdigest()[:12]
    month = start.astimezone().strftime('%Y-%m')
    return cache_dir / str(int(account_id)) / str(int(chat_id)) / f'{month}-{key}.sqlite3'


def valid_metadata(path, start, end):
    meta = load_metadata(path)
    if meta and meta['start'] == start.isoformat() and meta['end'] == end.isoformat():
        return meta
    return None


def canonical_emoji(label):
    return label.replace('\ufe0f', '').replace('\ufe0e', '')


class MonthSync:
    def __init__(self, client, entity, chat_id, emoji_cache, job, live=None, cooldown=None):
        self.client = client
        self.entity = entity
        self.chat_id = chat_id
        self.emoji_cache = emoji_cache
        self.job = job
        self.peer = None
        self.live = live
        self.cooldown = cooldown or FloodCooldown()

    async def honor_cooldown(self):
        delay = self.cooldown.remaining()
        if delay <= 0:
            return
        if self.live:
            self.live.publish(force=True)
        self.job.update(status='waiting', resume_at=self.cooldown.until, flood_streak=self.cooldown.streak)
        try:
            await asyncio.sleep(delay)
        finally:
            self.job.pop('resume_at', None)
        self.job['status'] = 'running'

    async def wait_after_flood(self, error):
        self.cooldown.record(error.seconds)
        await self.honor_cooldown()

    async def counts(self, reactions):
        counts = {}
        for reaction in getattr(reactions, 'results', None) or []:
            label = canonical_emoji(await _reaction_label(self.client, reaction.reaction, self.emoji_cache))
            if reaction.count > 0:
                counts[label] = counts.get(label, 0) + reaction.count
        return counts

    async def get_full_messages(self, ids):
        # A missing or deleted message is returned as None by Telethon.
        messages = await self.client.get_messages(self.entity, ids=ids)
        return {message.id: message for message in messages if message is not None}

    async def get_message_states(self, ids):
        if self.peer is None:
            self.peer = await self.client.get_input_entity(self.entity)
        message_ids = [types.InputMessageID(mid) for mid in ids]
        if isinstance(self.entity, Chat):
            response = await self.client(functions.messages.GetMessagesRequest(message_ids))
        else:
            response = await self.client(functions.channels.GetMessagesRequest(self.peer, message_ids))
        return {message.id: message for message in getattr(response, 'messages', [])
                if not isinstance(message, types.MessageEmpty) and message.id in ids
                and getattr(message, 'peer_id', None) is not None and utils.get_peer_id(message.peer_id) == int(self.chat_id)}

    async def refresh_batch(self, db, rows, by_id=False):
        ids = [row[0] for row in rows]
        old_counts = {row[0]: json.loads(row[1]) for row in rows}
        while True:
            try:
                deleted = set()
                if by_id:
                    full = await self.get_message_states(ids)
                    changes = {mid: await self.counts(getattr(message, 'reactions', None)) for mid, message in full.items()}
                    deleted = set(ids) - full.keys()
                else:
                    try:
                        if self.peer is None:
                            self.peer = await self.client.get_input_entity(self.entity)
                        response = await self.client(functions.messages.GetMessagesReactionsRequest(self.peer, ids))
                        updates = getattr(response, 'updates', None) or [getattr(response, 'update', None)]
                        changes = {update.msg_id: await self.counts(update.reactions) for update in updates
                                   if isinstance(update, types.UpdateMessageReactions) and update.msg_id in old_counts}
                        # Confirm disappearing positive reaction counts and deleted ranked messages.
                        missing = [mid for mid in ids if mid not in changes and old_counts[mid]]
                    except MsgIdInvalidError:
                        changes = {}
                        missing = ids
                    if missing:
                        full = await self.get_full_messages(missing)
                        for mid in missing:
                            if mid in full:
                                changes[mid] = await self.counts(getattr(full[mid], 'reactions', None))
                            else:
                                deleted.add(mid)
                # Apply after the entire batch succeeds. A flood-wait retry cannot double-count.
                for mid, counts in changes.items():
                    if counts != old_counts[mid]:
                        replace_reactions(db, mid, counts)
                        if self.live:
                            self.live.change(mid, counts)
                        self.job['changed'] += 1
                for mid in deleted:
                    delete_message(db, mid)
                    if self.live:
                        self.live.delete(mid)
                    self.job['changed'] += 1
                self.job['checked'] += len(ids)
                db.commit()
                if self.live and self.live.pending:
                    self.live.publish(force=True)
                return
            except (FloodWaitError, FloodPremiumWaitError) as error:
                await self.wait_after_flood(error)

    async def refresh_existing(self, db, high_water):
        count = db.execute('SELECT COUNT(*) FROM messages WHERE id <= ?', (high_water,)).fetchone()[0]
        # The reaction-only method is efficient for small sets. Larger sets use the
        # official message-by-ID method in 200-ID batches, but update only reactions.
        by_id = count > REACTION_BATCH
        batch_size = MESSAGE_BATCH if by_id else REACTION_BATCH
        cursor = 0
        while True:
            rows = db.execute('SELECT id, reactions FROM messages WHERE id > ? AND id <= ? ORDER BY id LIMIT ?', (cursor, high_water, batch_size)).fetchall()
            if not rows:
                break
            await self.refresh_batch(db, rows, by_id=by_id)
            cursor = rows[-1][0]
            await asyncio.sleep(0.5)

    async def read_history(self, db, start, end, high_water):
        last_id = 0
        newest_id = high_water
        while True:
            try:
                async for message in self.client.iter_messages(self.entity, offset_date=end, offset_id=last_id, min_id=high_water, limit=None, wait_time=1):
                    if message.date < start or message.id <= high_water:
                        break
                    if message.date >= end or (last_id and message.id >= last_id):
                        continue
                    reactions = await self.counts(getattr(message, 'reactions', None))
                    link = f'tg://openmessage?chat_id={self.entity.id}&message_id={message.id}' if isinstance(self.entity, Chat) else _message_link(self.chat_id, self.entity, message.id)
                    row = {'id': message.id, 'date': message.date.isoformat(), 'text': message.text or '', 'reactions': reactions, 'total': sum(reactions.values()), 'link': link}
                    store_message(db, row)
                    if self.live:
                        self.live.add(row)
                    newest_id = max(newest_id, message.id)
                    last_id = message.id
                    self.job['new'] += 1
                    if self.job['new'] % 250 == 0:
                        db.commit()
                        await asyncio.sleep(0)
                break
            except (FloodWaitError, FloodPremiumWaitError) as error:
                db.commit()
                await self.wait_after_flood(error)
        db.commit()
        if self.live and self.live.pending:
            self.live.publish(force=True)
        return newest_id

    async def sync(self, path, start, end, metadata, refresh_closed=True):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        working = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.sync')
        working.unlink(missing_ok=True)
        db = None
        # Use a disk copy during updates so a cancellation or crash preserves the last complete cache.
        try:
            if metadata:
                history_through = metadata.get('history_through', metadata['synced_at'])
                closed_and_complete = datetime.fromisoformat(history_through) >= end
                if closed_and_complete and not refresh_closed and (datetime.now(timezone.utc) - end).total_seconds() > 7 * 86400:
                    return metadata
                await asyncio.to_thread(shutil.copyfile, path, working)
                db = sqlite3.connect(working)
                old_high_water = high_water = int(metadata['high_water'])
                if not closed_and_complete:
                    history_through = datetime.now(timezone.utc).isoformat()
                    before = self.job['new']
                    high_water = await self.read_history(db, start, end, high_water)
                    if self.job['new'] > before:
                        # Commit newly arrived messages before the potentially slow reaction refresh.
                        interim = {**metadata, 'high_water': high_water, 'history_through': history_through,
                                   'scanned': db.execute('SELECT COUNT(*) FROM messages').fetchone()[0]}
                        save_metadata(db, interim)
                        db.commit()
                        db.close()
                        db = None
                        working.chmod(0o600)
                        working.replace(path)
                        await asyncio.to_thread(shutil.copyfile, path, working)
                        db = sqlite3.connect(working)
                await self.refresh_existing(db, old_high_water)
            else:
                db = create_store(working)
                history_through = datetime.now(timezone.utc).isoformat()
                high_water = await self.read_history(db, start, end, 0)
            metadata = {'start': start.isoformat(), 'end': end.isoformat(), 'high_water': high_water, 'history_through': history_through,
                        'synced_at': datetime.now(timezone.utc).isoformat(), 'scanned': db.execute('SELECT COUNT(*) FROM messages').fetchone()[0]}
            save_metadata(db, metadata)
            db.commit()
            db.close()
            db = None
            working.chmod(0o600)
            working.replace(path)
            return metadata
        finally:
            if db:
                db.close()
            working.unlink(missing_ok=True)
