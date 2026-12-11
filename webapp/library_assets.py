"""Immutable media/display payloads. Publish cold blobs before committing hot references."""
import hashlib
import json
import sqlite3
import zlib
from functools import lru_cache
from pathlib import Path


class Assets:
    def __init__(self, path):
        self.path = Path(str(path) + '.assets.sqlite3')
        self.db = None
        self.display = lru_cache(maxsize=40)(self._display)

    def open(self, create=False):
        if self.db is None:
            if not create and not self.path.is_file():
                raise ValueError('缺少作品媒体冷库，请恢复同目录的 .assets.sqlite3 文件')
            self.db = sqlite3.connect(self.path, timeout=30)
            self.db.execute('PRAGMA journal_mode=WAL')
            # A published blob must be durable before a hot reference can commit.
            self.db.execute('PRAGMA synchronous=FULL')
            if create:
                self.db.execute("""CREATE TABLE IF NOT EXISTS assets(
                    id BLOB UNIQUE NOT NULL,cover TEXT,avatar TEXT,media BLOB NOT NULL)""")
        return self.db

    def store(self, item, media):
        cover, avatar = item.pop('cover',''), item.pop('avatar','')
        blob = json.dumps(media,ensure_ascii=False,separators=(',',':'),sort_keys=True).encode()
        public = json.dumps([cover,avatar],ensure_ascii=False,separators=(',',':')).encode()
        key = hashlib.sha256(public+b'\x00'+blob).digest()
        self.open(create=True).execute('INSERT OR IGNORE INTO assets VALUES(?,?,?,?)',
                                       (key,cover,avatar,zlib.compress(blob)))
        return key

    def _row(self,key,columns):
        row = self.open().execute('SELECT '+columns+' FROM assets WHERE id=?',(key,)).fetchone()
        if row is None:
            raise ValueError('冷库中缺少作品媒体，请恢复匹配的 .assets.sqlite3 文件')
        return row

    def _display(self,key):
        return self._row(key,'cover,avatar')

    def field(self,key,name):
        if key is None:
            return '{}' if name=='media' else ''
        if name=='media':
            return zlib.decompress(self._row(key,'media')[0]).decode()
        return self.display(key)[0 if name=='cover' else 1]

    def publish(self):
        if self.db is not None:
            self.db.commit()

    def close(self):
        self.display.cache_clear()
        if self.db is not None:
            self.db.close()
