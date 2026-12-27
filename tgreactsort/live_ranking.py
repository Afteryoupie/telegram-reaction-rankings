"""A paginable job database that is updated in batches while history is fetched."""
import sqlite3
import time
from datetime import datetime, timezone

from ranking_store import delete_message, replace_reactions, store_message


class LiveRanking:
    def __init__(self, path, job, info, month, months, start, scanned, reacted, emojis):
        self.db = sqlite3.connect(path)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.job = job
        self.scanned = scanned
        self.reacted = reacted
        self.emojis = set(emojis)
        self.version = 0
        self.pending = 0
        self.last_publish = 0.0
        self.info = {'chat': info, 'month': month, 'months': months, 'start_month': start.astimezone().strftime('%Y-%m')}
        self.publish(force=True)

    def add(self, row):
        # New history IDs and initial cached months are non-overlapping; UPSERT still makes retries safe.
        existing = self.db.execute('SELECT total FROM messages WHERE id=?', (row['id'],)).fetchone()
        if existing is None:
            self.scanned += 1
        else:
            self.reacted -= int(existing[0] > 0)
        store_message(self.db, row)
        self.reacted += int(row['total'] > 0)
        self.emojis.update(row['reactions'])
        self.pending += 1
        self.publish(force=self.version == 1)

    def change(self, message_id, counts):
        prior = self.db.execute('SELECT total FROM messages WHERE id=?', (message_id,)).fetchone()
        if prior is None:
            return
        replace_reactions(self.db, message_id, counts)
        self.reacted += int(bool(counts)) - int(prior[0] > 0)
        self.emojis.update(counts)
        self.pending += 1

    def delete(self, message_id):
        prior = self.db.execute('SELECT total FROM messages WHERE id=?', (message_id,)).fetchone()
        if prior is not None:
            delete_message(self.db, message_id)
            self.scanned -= 1
            self.reacted -= int(prior[0] > 0)
            self.pending += 1

    def publish(self, force=False):
        now = time.monotonic()
        if not force and (not self.pending or (self.pending < 100 and now - self.last_publish < 1)):
            return
        self.db.commit()
        self.version += 1
        self.pending = 0
        self.last_publish = now
        self.job['live_result'] = {**self.info, 'scanned': self.scanned, 'reacted': self.reacted,
                                   'complete': False, 'cached': False, 'live': True, 'version': self.version,
                                   'emojis': sorted(self.emojis), 'fetched_at': datetime.now(timezone.utc).isoformat()}

    def close(self):
        try:
            self.publish(force=True)
        finally:
            self.db.close()
