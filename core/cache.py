"""Local checkpoints and expiring per-source metadata. No pickled objects."""
import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path


def task_key(movie, output, move):
    files = []
    for name in movie.files:
        stat = os.stat(name)
        files.append((os.path.normcase(os.path.realpath(name)), stat.st_size, stat.st_mtime_ns))
    payload = [movie.dvdid, movie.cid, movie.data_src, files, os.path.abspath(output), move]
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


class Store:
    def __init__(self, path, readonly=False):
        self.path = os.path.abspath(path)
        self.readonly = readonly
        if readonly:
            self.path = Path(self.path).as_uri() + '?mode=ro'
            return
        self.query('CREATE TABLE IF NOT EXISTS tasks (key TEXT PRIMARY KEY, status TEXT, detail TEXT)')
        self.query('CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, stamp REAL, data TEXT)')

    def query(self, sql, *values):
        with closing(sqlite3.connect(self.path, timeout=10, uri=self.readonly)) as db, db:
            return db.execute(sql, values).fetchone()

    def mark(self, key, status, detail=''):
        self.query('INSERT OR REPLACE INTO tasks VALUES (?,?,?)', key, status, detail)

    def selected(self, key, resume, failed):
        if not (resume or failed):
            return True
        row = self.query('SELECT status,detail FROM tasks WHERE key=?', key)
        if failed:
            return bool(row and row[0] == 'failed')
        if resume and row and row[0] == 'done':
            return not all(os.path.isfile(path) for path in json.loads(row[1]))
        return True

    def load(self, key, ttl):
        row = self.query('SELECT data FROM metadata WHERE key=? AND stamp>?', key, time.time()-ttl)
        return json.loads(row[0]) if row else None

    def save(self, key, data):
        self.query('INSERT OR REPLACE INTO metadata VALUES (?,?,?)', key, time.time(),
                   json.dumps(data, ensure_ascii=False))
