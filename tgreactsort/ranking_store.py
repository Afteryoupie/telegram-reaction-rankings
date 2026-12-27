"""Disk-backed reaction counts with ranked pagination and streaming CSV export."""
import csv
import io
import json
import re
import sqlite3
from contextlib import closing

SENTIMENT_POSITIVE = '__pos__'
SENTIMENT_NEGATIVE = '__neg__'

POSITIVE_EMOJIS = frozenset({
    '👍', '❤', '🔥', '🥰', '👏', '😁', '🎉', '🤩', '🙏', '👌',
    '😍', '💯', '❤‍🔥', '⚡', '🏆', '🍓', '🍾', '💋', '😇', '🤗',
    '😘', '🫡', '🤝', '✍', '😎', '🥳', '💪', '🌟', '✨', '💖',
    '💗', '💓', '💞', '💕', '💐', '🌹', '🥂', '🥇', '🎖', '❤‍🩹',
    '😊', '😄', '😃', '😀', '😆', '🥹', '🫶', '🙌', '⭐', '💎',
})

NEGATIVE_EMOJIS = frozenset({
    '👎', '💩', '🤮', '🤢', '🤬', '😡', '😠', '🤡', '💔', '😢',
    '😭', '😱', '😰', '😨', '😤', '😒', '🙄', '😑', '😐', '🤨',
    '😴', '🖕', '💀', '☠', '🪦', '🥀', '🤦', '🤷', '😖', '😫',
    '😩', '🥺', '😞', '😔', '😟', '😕', '🙁', '☹', '😣', '😵',
})


def reaction_score(reactions, emoji):
    if not emoji:
        return sum(reactions.values())
    if emoji == SENTIMENT_POSITIVE:
        pos = sum(cnt for em, cnt in reactions.items() if em in POSITIVE_EMOJIS)
        neg = sum(cnt for em, cnt in reactions.items() if em in NEGATIVE_EMOJIS)
        return pos if (pos > 0 and pos >= neg) else 0
    if emoji == SENTIMENT_NEGATIVE:
        neg = sum(cnt for em, cnt in reactions.items() if em in NEGATIVE_EMOJIS)
        pos = sum(cnt for em, cnt in reactions.items() if em in POSITIVE_EMOJIS)
        return neg if (neg > 0 and neg >= pos) else 0
    return reactions.get(emoji, 0)


def _sentiment_sql_parts(emoji):
    target = tuple(sorted(POSITIVE_EMOJIS if emoji == SENTIMENT_POSITIVE else NEGATIVE_EMOJIS))
    opp = tuple(sorted(NEGATIVE_EMOJIS if emoji == SENTIMENT_POSITIVE else POSITIVE_EMOJIS))
    t_ph = ','.join('?' for _ in target)
    o_ph = ','.join('?' for _ in opp)
    return t_ph, o_ph, list(target) + list(opp)


def create_store(path):
    connection = sqlite3.connect(path.resolve().as_uri() + '?mode=rwc', uri=True)
    connection.executescript('''
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY, date TEXT NOT NULL, text TEXT NOT NULL,
            total INTEGER NOT NULL, link TEXT NOT NULL, reactions TEXT NOT NULL
        );
        CREATE INDEX total_rank ON messages(total DESC, id DESC);
        CREATE TABLE reaction_counts (
            emoji TEXT NOT NULL, count INTEGER NOT NULL, total INTEGER NOT NULL,
            message_id INTEGER NOT NULL, PRIMARY KEY (emoji, message_id)
        );
        CREATE INDEX emoji_rank ON reaction_counts(emoji, count DESC, total DESC, message_id DESC);
        CREATE INDEX reaction_message_id ON reaction_counts(message_id);
        CREATE TABLE cache_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    ''')
    return connection


def store_message(connection, row):
    connection.execute('DELETE FROM reaction_counts WHERE message_id = ?', (row['id'],))
    connection.execute('INSERT OR REPLACE INTO messages VALUES (?, ?, ?, ?, ?, ?)', (
        row['id'], row['date'], row['text'], row['total'], row['link'],
        json.dumps(row['reactions'], ensure_ascii=False),
    ))
    connection.executemany('INSERT INTO reaction_counts VALUES (?, ?, ?, ?)', (
        (emoji, count, row['total'], row['id']) for emoji, count in row['reactions'].items()
    ))


def replace_reactions(connection, message_id, counts):
    total = sum(counts.values())
    connection.execute('UPDATE messages SET total=?, reactions=? WHERE id=?', (total, json.dumps(counts, ensure_ascii=False), message_id))
    connection.execute('DELETE FROM reaction_counts WHERE message_id=?', (message_id,))
    connection.executemany('INSERT INTO reaction_counts VALUES (?, ?, ?, ?)', (
        (emoji, count, total, message_id) for emoji, count in counts.items()
    ))


def delete_message(connection, message_id):
    connection.execute('DELETE FROM reaction_counts WHERE message_id=?', (message_id,))
    connection.execute('DELETE FROM messages WHERE id=?', (message_id,))


def save_metadata(connection, metadata):
    connection.executemany('INSERT OR REPLACE INTO cache_meta VALUES (?, ?)', ((key, str(value)) for key, value in metadata.items()))


def load_metadata(path):
    if not path.is_file():
        return None
    try:
        with closing(open_store(path)) as conn:
            meta = dict(conn.execute('SELECT key, value FROM cache_meta'))
            if not {'start', 'end', 'synced_at', 'high_water', 'scanned'} <= meta.keys():
                return None
            return meta
    except sqlite3.DatabaseError:
        return None


def combine_stores(paths, destination, include_unreacted=False):
    """Build an immutable result from persistent per-month caches, using disk-backed SQL."""
    with closing(create_store(destination)) as db:
        for path in paths:
            db.execute('ATTACH DATABASE ? AS cached', (path.as_uri() + '?mode=ro',))
            db.execute('INSERT INTO messages SELECT * FROM cached.messages' + ('' if include_unreacted else ' WHERE total > 0'))
            db.execute('INSERT INTO reaction_counts SELECT * FROM cached.reaction_counts')
            db.commit()
            db.execute('DETACH DATABASE cached')
        count = db.execute('SELECT COUNT(*) FROM messages WHERE total > 0').fetchone()[0]
        emojis = [row[0] for row in db.execute('SELECT emoji FROM reaction_counts GROUP BY emoji ORDER BY SUM(count) DESC, emoji')]
    return count, emojis


def available_emojis(path):
    with closing(open_store(path)) as connection:
        return [row[0] for row in connection.execute(
            'SELECT emoji FROM reaction_counts GROUP BY emoji ORDER BY SUM(count) DESC, emoji'
        )]


def open_store(path):
    connection = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def ranked_rows(connection, emoji, limit=None, offset=0, keyword=''):
    keyword = (keyword or '').strip()
    if emoji in (SENTIMENT_POSITIVE, SENTIMENT_NEGATIVE):
        t_ph, o_ph, params = _sentiment_sql_parts(emoji)
        sql = f'''SELECT m.*,
                         SUM(CASE WHEN r.emoji IN ({t_ph}) THEN r.count ELSE 0 END) AS sent_count,
                         SUM(CASE WHEN r.emoji IN ({o_ph}) THEN r.count ELSE 0 END) AS opp_count
                  FROM messages m
                  JOIN reaction_counts r ON r.message_id = m.id'''
        if keyword:
            sql += ' WHERE INSTR(LOWER(m.text), LOWER(?)) > 0'
            params.append(keyword)
        sql += ' GROUP BY m.id HAVING sent_count > 0 AND sent_count >= opp_count ORDER BY sent_count DESC, m.total DESC, m.id DESC'
    elif emoji:
        sql = '''SELECT m.* FROM reaction_counts r JOIN messages m ON m.id = r.message_id
                 WHERE r.emoji = ?'''
        params = [emoji]
        if keyword:
            sql += ' AND INSTR(LOWER(m.text), LOWER(?)) > 0'
            params.append(keyword)
        sql += ' ORDER BY r.count DESC, r.total DESC, r.message_id DESC'
    else:
        sql = 'SELECT * FROM messages WHERE total > 0'
        params = []
        if keyword:
            sql += ' AND INSTR(LOWER(text), LOWER(?)) > 0'
            params.append(keyword)
        sql += ' ORDER BY total DESC, id DESC'
    if limit is not None:
        sql += ' LIMIT ? OFFSET ?'
        params.extend([limit, offset])
    for record in connection.execute(sql, params):
        row = dict(record)
        row.pop('sent_count', None)
        row.pop('opp_count', None)
        row['reactions'] = json.loads(row['reactions'])
        yield row


def ranking_page(path, emoji, offset, size, keyword=''):
    keyword = (keyword or '').strip()
    with closing(open_store(path)) as connection:
        connection.execute('BEGIN')
        if emoji in (SENTIMENT_POSITIVE, SENTIMENT_NEGATIVE):
            t_ph, o_ph, params = _sentiment_sql_parts(emoji)
            where = ''
            if keyword:
                where = ' WHERE INSTR(LOWER(m.text), LOWER(?)) > 0'
                params.append(keyword)
            count, highest = connection.execute(
                f'''SELECT COUNT(*), MAX(sent_count) FROM (
                        SELECT SUM(CASE WHEN r.emoji IN ({t_ph}) THEN r.count ELSE 0 END) AS sent_count,
                               SUM(CASE WHEN r.emoji IN ({o_ph}) THEN r.count ELSE 0 END) AS opp_count
                        FROM messages m
                        JOIN reaction_counts r ON r.message_id = m.id{where}
                        GROUP BY m.id
                        HAVING sent_count > 0 AND sent_count >= opp_count
                    )''',
                params,
            ).fetchone()
        elif emoji:
            if keyword:
                count, highest = connection.execute(
                    '''SELECT COUNT(*), MAX(r.count) FROM reaction_counts r
                       JOIN messages m ON m.id = r.message_id
                       WHERE r.emoji = ? AND INSTR(LOWER(m.text), LOWER(?)) > 0''',
                    (emoji, keyword),
                ).fetchone()
            else:
                count, highest = connection.execute(
                    'SELECT COUNT(*), MAX(count) FROM reaction_counts WHERE emoji = ?', (emoji,)
                ).fetchone()
        else:
            if keyword:
                count, highest = connection.execute(
                    'SELECT COUNT(*), MAX(total) FROM messages WHERE total > 0 AND INSTR(LOWER(text), LOWER(?)) > 0',
                    (keyword,),
                ).fetchone()
            else:
                count, highest = connection.execute('SELECT COUNT(*), MAX(total) FROM messages WHERE total > 0').fetchone()
        return {
            'matches': count, 'highest': highest or 0,
            'messages': list(ranked_rows(connection, emoji, size, offset, keyword=keyword)),
        }


def csv_cell(value):
    text = str(value if value is not None else '')
    # Prevent spreadsheet software from interpreting user-provided text as a formula.
    return "'" + text if re.match(r'^\s*[=+\-@]', text) else text


def csv_chunks(path, emoji, keyword=''):
    with closing(open_store(path)) as connection:
        buffer = io.StringIO(newline='')
        writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
        writer.writerow(['名次', '日期', '所選表情數', '全部反應數', '表情明細', '訊息', '連結'])
        yield b'\xef\xbb\xbf' + buffer.getvalue().encode('utf-8')
        buffer.seek(0)
        buffer.truncate()
        for index, row in enumerate(ranked_rows(connection, emoji, keyword=keyword), 1):
            selected = reaction_score(row['reactions'], emoji) if emoji else row['total']
            breakdown = ', '.join(f'{label}: {count}' for label, count in row['reactions'].items())
            writer.writerow(map(csv_cell, (index, row['date'], selected, row['total'], breakdown, row['text'], row['link'])))
            if index % 250 == 0:
                yield buffer.getvalue().encode('utf-8')
                buffer.seek(0)
                buffer.truncate()
        if buffer.tell():
            yield buffer.getvalue().encode('utf-8')


def cross_chat_top(chat_stores, offset=0, size=10, keyword='', emoji='', sort_mode='hot', min_date_iso=''):
    """Aggregate top reacted messages across multiple cached chats purely from local SQLite files.

    chat_stores: list of (chat_id, chat_title, [Path, ...])
    sort_mode: 'hot' (absolute count) or 'darkhorse' (Bayesian-smoothed relative multiple of chat mean)
    Returns {'matches': int, 'messages': [...], 'chats_used': int, 'scanned': int, 'emojis': [...]}
    """
    keyword = (keyword or '').strip()
    keyword_lower = keyword.lower()
    emoji = (emoji or '').strip()
    min_date_iso = (min_date_iso or '').strip()

    per_chat_rows = []
    chat_means = {}
    emoji_totals = {}
    chats_used = 0
    total_scanned = 0

    for chat_id, chat_title, paths in chat_stores:
        cid = str(chat_id)
        chat_items = []
        seen_ids = set()
        chat_had_data = False
        for path in paths:
            if not path.is_file():
                continue
            try:
                with closing(open_store(path)) as conn:
                    meta_row = conn.execute("SELECT value FROM cache_meta WHERE key='scanned'").fetchone()
                    if meta_row:
                        total_scanned += int(meta_row[0])
                    rows = conn.execute('SELECT * FROM messages WHERE total > 0').fetchall()
                    chat_had_data = True
                    for record in rows:
                        mid = record['id']
                        if mid in seen_ids:
                            continue
                        seen_ids.add(mid)
                        item = dict(record)
                        item['reactions'] = json.loads(item['reactions'])
                        item['chat_id'] = cid
                        item['chat_title'] = chat_title
                        chat_items.append(item)
            except sqlite3.DatabaseError:
                continue
        if chat_had_data:
            chats_used += 1
        if chat_items:
            # Compute baseline average popularity for this chat before keyword/date narrowing
            if emoji:
                scores_for_mean = [reaction_score(it['reactions'], emoji) for it in chat_items]
                scores_for_mean = [s for s in scores_for_mean if s > 0]
            else:
                scores_for_mean = [it['total'] for it in chat_items if it['total'] > 0]
            chat_means[cid] = (sum(scores_for_mean) / len(scores_for_mean)) if scores_for_mean else 1.0
            per_chat_rows.extend(chat_items)

    matched = []
    for item in per_chat_rows:
        if min_date_iso and item['date'] < min_date_iso:
            continue
        if keyword_lower and keyword_lower not in (item['text'] or '').lower():
            continue
        for em, cnt in item['reactions'].items():
            if cnt > 0:
                emoji_totals[em] = emoji_totals.get(em, 0) + cnt
        score = reaction_score(item['reactions'], emoji) if emoji else item['total']
        if score <= 0:
            continue
        avg = chat_means.get(item['chat_id'], 1.0)
        enriched = {
            **item,
            'score': score,
            'chat_avg': avg,
            'ratio': score / max(avg, 1.0),
            'darkhorse_score': score / (avg + 5.0),
        }
        matched.append(enriched)

    if sort_mode == 'darkhorse':
        matched.sort(key=lambda r: (r['darkhorse_score'], r['score'], r['date'], r['id']), reverse=True)
    else:
        matched.sort(key=lambda r: (r['score'], r['total'], r['date'], r['id']), reverse=True)

    emojis = [em for em, _ in sorted(emoji_totals.items(), key=lambda kv: (-kv[1], kv[0]))]
    sliced = matched if size is None else matched[offset : offset + size]
    return {
        'matches': len(matched),
        'messages': sliced,
        'chats_used': chats_used,
        'scanned': total_scanned,
        'emojis': emojis,
    }


def cross_chat_csv_chunks(chat_stores, emoji='', keyword='', sort_mode='hot'):
    data = cross_chat_top(
        chat_stores, offset=0, size=None, keyword=keyword, emoji=emoji, sort_mode=sort_mode
    )
    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
    writer.writerow(['名次', '群組／頻道', '日期', '所選表情數', '全部反應數', '群均倍數', '表情明細', '訊息', '連結'])
    yield b'\xef\xbb\xbf' + buffer.getvalue().encode('utf-8')
    buffer.seek(0)
    buffer.truncate()
    for index, row in enumerate(data['messages'], 1):
        breakdown = ', '.join(f'{label}: {count}' for label, count in row['reactions'].items())
        ratio_str = f"{row['ratio']:.1f}x"
        writer.writerow(map(csv_cell, (
            index, row['chat_title'], row['date'], row['score'], row['total'],
            ratio_str, breakdown, row['text'], row['link'],
        )))
        if index % 250 == 0:
            yield buffer.getvalue().encode('utf-8')
            buffer.seek(0)
            buffer.truncate()
    if buffer.tell():
        yield buffer.getvalue().encode('utf-8')
