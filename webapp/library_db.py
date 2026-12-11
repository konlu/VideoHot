"""SQLite schema and migration for the account library."""
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

V1 = 'normalize_cached_media_v1'
V2 = 'v2_structured_works_fts5'
V3 = 'v3_persistent_jobs'
V4 = 'v4_work_content_media_path'
V5 = 'v5_account_starred'
V6 = 'v6_radar_snapshots_evidence'
VACUUM_PENDING = 'v2_vacuum_pending'

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS accounts (
        id TEXT PRIMARY KEY, platform TEXT, remote_id TEXT, name TEXT,
        category TEXT, source TEXT, avatar TEXT DEFAULT '', refreshed TEXT DEFAULT '', error TEXT DEFAULT '',
        UNIQUE(platform, remote_id))""",
    """CREATE TABLE IF NOT EXISTS works (
        account_id TEXT, id TEXT, position INTEGER, data TEXT, first_seen TEXT,
        note TEXT DEFAULT '', unseen INTEGER DEFAULT 0, PRIMARY KEY(account_id,id))""",
    "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)",
    "CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY)",
    """CREATE TABLE IF NOT EXISTS work_content (
        account_id TEXT, work_id TEXT, transcript TEXT DEFAULT '', transcript_source TEXT DEFAULT '',
        analysis TEXT DEFAULT '', analysis_mode TEXT DEFAULT '', updated TEXT DEFAULT '', error TEXT DEFAULT '',
        exported_path TEXT DEFAULT '', exported_updated TEXT DEFAULT '', media_path TEXT DEFAULT '', PRIMARY KEY(account_id,work_id))""",
)


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def pick(obj, keys):
    return {k: obj[k] for k in keys.split() if isinstance(obj, dict) and k in obj}


def media_metadata(raw):
    """Preserve transcript acquisition inputs in their original platform shape."""
    result = pick(raw, 'aweme_id objectNonceId subtitle_infos')
    def media_fields(media):
        out = pick(media, 'subtitle_infos')
        if media.get('audio'):
            out['audio'] = pick(media['audio'], 'url url_list')
        return out
    video = raw.get('video') or {}
    if video:
        slim = media_fields(video)
        if video.get('bit_rate_audio'):
            slim['bit_rate_audio'] = [
                {'audio_meta': pick(track.get('audio_meta'), 'url_list')}
                for track in video['bit_rate_audio'] if isinstance(track, dict)]
        if video.get('bit_rate'):
            slim['bit_rate'] = []
            for track in video['bit_rate']:
                if isinstance(track, dict):
                    entry = pick(track, 'bit_rate data_size')
                    entry['play_addr'] = pick(track.get('play_addr'), 'url_list data_size')
                    slim['bit_rate'].append(entry)
        result['video'] = slim
    media = ((raw.get('objectDesc') or {}).get('media') or [{}])[0] or {}
    if media:
        slim = {**media_fields(media), **pick(media, 'url urlToken decodeKey fileSize')}
        if media.get('spec'):
            slim['spec'] = [pick(spec, 'fileFormat bitRate fileSize width height') for spec in media['spec']]
        result['objectDesc'] = {'media': [slim]}
    return result


def backup(db_path):
    target = Path(str(db_path) + '.pre_v2.bak')
    if target.exists():
        return
    # The caller holds BEGIN IMMEDIATE. A second connection reads the last
    # committed snapshot, including WAL frames, while competing writers wait.
    fd, staging = tempfile.mkstemp(dir=target.parent, prefix=target.name+'.', suffix='.tmp')
    os.close(fd)
    try:
        with closing(sqlite3.connect(db_path)) as src, closing(sqlite3.connect(staging)) as dest:
            src.backup(dest)
            dest.execute('PRAGMA journal_mode=DELETE')
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        dated = Path(str(db_path) + '.pre_v2.' + stamp + '.bak')
        os.replace(staging, dated)
        try:
            os.link(dated, target)  # Both restore names share bytes on NTFS and POSIX.
        except OSError:
            # FAT/network mounts can lack hard links. Publish the alias atomically.
            with closing(sqlite3.connect(dated)) as src, closing(sqlite3.connect(staging)) as dest:
                src.backup(dest)
            os.replace(staging,target)
    finally:
        Path(staging).unlink(missing_ok=True)


def add_columns(db, table, declarations):
    names = {row[1] for row in db.execute(f'PRAGMA table_xinfo({table})')}
    for name, declaration in declarations.items():
        if name not in names:
            db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {declaration}')


def create_search(db):
    # External content avoids a second copy of every caption and transcript.
    # Padding lets the trigram vocabulary resolve one- and two-character prefixes,
    # including occurrences at the very end of a field.
    def indexed(expr):
        return f"CASE WHEN {expr} <> '' THEN vca_fold({expr}) || char(1,1) ELSE '' END"
    db.execute(f"""CREATE VIEW works_search AS SELECT w.rowid AS rowid, w.account_id, w.id AS work_id,
        {indexed('w.title')} AS title, {indexed('c.transcript')} AS transcript, {indexed('c.analysis')} AS analysis
        FROM works w LEFT JOIN work_content c ON c.account_id=w.account_id AND c.work_id=w.id""")
    ddl = """CREATE VIRTUAL TABLE works_fts USING fts5(account_id UNINDEXED, work_id UNINDEXED,
        title, transcript, analysis, content=works_search, detail=none, columnsize=0, tokenize='{}')"""
    try:
        db.execute(ddl.format('trigram'))
    except sqlite3.OperationalError as exc:
        if 'tokenizer' not in str(exc):
            raise
        db.execute(ddl.format('unicode61'))
    db.execute("INSERT INTO works_fts(works_fts) VALUES('rebuild')")
    db.execute("INSERT INTO works_fts(works_fts) VALUES('optimize')")
    db.execute("CREATE VIRTUAL TABLE works_vocabulary USING fts5vocab(works_fts, 'row')")
    for table, wid in [('works', 'id'), ('work_content', 'work_id')]:
        cols = 'data' if table == 'works' else 'transcript,analysis'
        # Content INSERT/DELETE also replaces the join's empty transcript.
        for op in ('INSERT', 'UPDATE OF '+cols, 'DELETE'):
            for timing, ref in [('BEFORE', 'OLD'), ('AFTER', 'NEW')]:
                if table == 'works' and ((op == 'INSERT' and timing == 'BEFORE') or
                                         (op == 'DELETE' and timing == 'AFTER')):
                    continue
                if op == 'INSERT':
                    ref = 'NEW'
                elif op == 'DELETE':
                    ref = 'OLD'
                remove = timing == 'BEFORE'
                fields = 'rowid,account_id,work_id,title,transcript,analysis'
                extra_col, extra_value = ('works_fts,', "'delete',") if remove else ('', '')
                condition = ''
                if table == 'work_content' and op == 'INSERT' and timing == 'BEFORE':
                    condition = (' WHEN NOT EXISTS (SELECT 1 FROM work_content WHERE '
                                 'account_id=NEW.account_id AND work_id=NEW.work_id)')
                if table == 'works' and op.startswith('UPDATE'):
                    condition = ' WHEN OLD.title IS NOT NEW.title'
                if table == 'work_content' and op.startswith('UPDATE'):
                    condition = ' WHEN OLD.transcript IS NOT NEW.transcript OR OLD.analysis IS NOT NEW.analysis'
                db.execute(f"""CREATE TRIGGER fts_{table}_{op.split()[0]}_{timing}
                    {timing} {op} ON {table}{condition} BEGIN
                    INSERT INTO works_fts({extra_col}{fields}) SELECT {extra_value}{fields}
                    FROM works_search WHERE account_id={ref}.account_id AND work_id={ref}.{wid};
                    END""")


def markers(db):
    try:
        return {r[0] for r in db.execute('SELECT name FROM schema_migrations')}
    except sqlite3.OperationalError as exc:
        if 'no such table' not in str(exc):
            raise
        return set()


def initialize(db, db_path, normalize):
    done = markers(db)
    if {V1, V2, V3, V4, V5, V6} <= done and VACUUM_PENDING not in done:
        return
    with db:
        db.execute('BEGIN IMMEDIATE')
        done = markers(db)
        legacy = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='works'").fetchone()
        if V2 not in done and legacy:
            backup(db_path)
        for statement in SCHEMA:
            db.execute(statement)
        add_columns(db, 'accounts', {'avatar': "TEXT DEFAULT ''", 'history_complete': 'INTEGER DEFAULT 0', 'starred': 'INTEGER DEFAULT 0'})
        add_columns(db, 'works', {'unseen': 'INTEGER DEFAULT 0', 'asset_id': 'BLOB'})
        add_columns(db, 'work_content', {'commerce_json': "TEXT DEFAULT ''", 'media_path': "TEXT DEFAULT ''"})
        if V1 not in done or V2 not in done:
            rows = db.execute("""SELECT w.rowid,w.id,w.account_id,w.data,w.asset_id,a.platform
                FROM works w LEFT JOIN accounts a ON w.account_id=a.id ORDER BY w.rowid""")
            for row in rows:
                item = json.loads(row['data'])
                raw = item.pop('raw', {}) or {}
                if V1 not in done and row['platform']:
                    metadata = raw or json.loads(db.assets.field(row['asset_id'],'media'))
                    fields = normalize(metadata, row['platform'])
                    for key, value in fields.items():
                        if key != 'raw' and item.get(key) in (None, '') and value:
                            item[key] = value
                    item['id'] = row['id']
                    if item.get('avatar'):
                        db.execute("UPDATE accounts SET avatar=? WHERE id=? AND COALESCE(avatar,'')=''",
                                   (item['avatar'], row['account_id']))
                if not item.get('published'):
                    item['published'] = raw.get('createTime') or raw.get('createtime') or raw.get('create_time')
                ref = row['asset_id']
                if V2 not in done:
                    ref = db.assets.store(item, media_metadata(raw))
                db.execute('UPDATE works SET data=?,asset_id=? WHERE rowid=?',(packed(item),ref,row[0]))
            db.assets.publish()
        db.execute('INSERT OR IGNORE INTO schema_migrations VALUES(?)', (V1,))
        if V2 not in done:
            # Generated columns keep SQL indexes and legacy data-only writers consistent.
            types = dict(title='TEXT', url='TEXT', cover='TEXT', published='INTEGER', duration='REAL',
                         likes='INTEGER', collects='INTEGER', comments='INTEGER', shares='INTEGER', is_video='INTEGER')
            expressions = {k: f"json_extract(data,'$.{k}')" for k in types}
            for key,default in (('title',"''"),('url',"''"),('duration','0'),('is_video','1')):
                expressions[key] = f"coalesce({expressions[key]},{default})"
            types['media_meta'] = 'TEXT'
            expressions['media_meta'] = "vca_asset(asset_id,'media')"
            expressions['cover'] = "coalesce(json_extract(data,'$.cover'),vca_asset(asset_id,'cover'))"
            expressions['published'] = """coalesce(nullif(json_extract(data,'$.published'),0),
                json_extract(data,'$.raw.createTime'),json_extract(data,'$.raw.createtime'),json_extract(data,'$.published'))"""
            add_columns(db, 'works', {k: f'{t} GENERATED ALWAYS AS ({expressions[k]}) VIRTUAL' for k,t in types.items()})
            db.execute('CREATE INDEX idx_works_acc_pos ON works(account_id,position)')
            db.execute('CREATE INDEX idx_works_published ON works(published DESC)')
            db.execute('CREATE INDEX idx_works_likes ON works(likes DESC)')
            db.execute("CREATE INDEX idx_works_note ON works(account_id) WHERE TRIM(COALESCE(note,'')) <> ''")
            create_search(db)
            db.execute('INSERT INTO schema_migrations VALUES(?)', (V2,))
            if legacy:
                db.execute('INSERT INTO schema_migrations VALUES(?)', (VACUUM_PENDING,))
        if V3 not in done:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, account_id TEXT, account_name TEXT, mode TEXT, destination TEXT,
                kind TEXT DEFAULT '', status TEXT, total INTEGER DEFAULT 0, done INTEGER DEFAULT 0,
                created_at REAL, started_at REAL, finished_at REAL,
                stage TEXT DEFAULT '', stage_percent REAL, stage_detail TEXT DEFAULT '',
                current_title TEXT DEFAULT '', ids_json TEXT DEFAULT '[]',
                saved_json TEXT DEFAULT '[]', notes_json TEXT DEFAULT '[]', errors_json TEXT DEFAULT '[]')""")
            db.execute("""CREATE TABLE IF NOT EXISTS job_items (
                job_id TEXT, work_id TEXT, title TEXT DEFAULT '', status TEXT DEFAULT 'queued',
                stage TEXT DEFAULT '', error TEXT DEFAULT '', updated_at REAL,
                PRIMARY KEY (job_id, work_id))""")
            db.execute('CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC)')
            db.execute('INSERT INTO schema_migrations VALUES(?)', (V3,))
        if V4 not in done:
            add_columns(db, 'work_content', {'media_path': "TEXT DEFAULT ''"})
            db.execute('INSERT INTO schema_migrations VALUES(?)', (V4,))
        if V5 not in done:
            add_columns(db, 'accounts', {'starred': 'INTEGER DEFAULT 0'})
            db.execute('INSERT INTO schema_migrations VALUES(?)', (V5,))
        if V6 not in done:
            add_columns(db, 'work_content', {'evidence_json': "TEXT DEFAULT ''"})
            db.execute("""CREATE TABLE IF NOT EXISTS work_snapshots (
                account_id TEXT NOT NULL,
                work_id TEXT NOT NULL,
                captured_at INTEGER NOT NULL,
                likes INTEGER DEFAULT 0,
                collects INTEGER DEFAULT 0,
                comments INTEGER DEFAULT 0,
                shares INTEGER DEFAULT 0,
                PRIMARY KEY (account_id, work_id, captured_at))""")
            db.execute('CREATE INDEX IF NOT EXISTS idx_snapshots_work_time ON work_snapshots(account_id, work_id, captured_at DESC)')
            db.execute('CREATE INDEX IF NOT EXISTS idx_snapshots_time ON work_snapshots(captured_at DESC)')
            db.execute("""CREATE TABLE IF NOT EXISTS radar_rules (
                account_id TEXT PRIMARY KEY,
                enabled INTEGER DEFAULT 1,
                interval_minutes INTEGER DEFAULT 60,
                auto_analyze INTEGER DEFAULT 0,
                min_likes INTEGER DEFAULT 0,
                last_run_at REAL DEFAULT 0,
                last_status TEXT DEFAULT '',
                last_summary TEXT DEFAULT '',
                next_run_at REAL DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS radar_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT,
                account_name TEXT DEFAULT '',
                started_at REAL,
                finished_at REAL,
                status TEXT,
                new_works INTEGER DEFAULT 0,
                breakouts INTEGER DEFAULT 0,
                queued_jobs INTEGER DEFAULT 0,
                summary TEXT DEFAULT '')""")
            db.execute('CREATE INDEX IF NOT EXISTS idx_radar_runs_started ON radar_runs(started_at DESC)')
            db.execute('INSERT INTO schema_migrations VALUES(?)', (V6,))
    if VACUUM_PENDING in markers(db):
        db.execute('VACUUM')
        with db:
            db.execute('DELETE FROM schema_migrations WHERE name=?', (VACUUM_PENDING,))
