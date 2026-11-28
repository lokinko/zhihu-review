"""Private local storage, transaction helpers, and system credentials."""

from contextlib import contextmanager
from pathlib import Path
import ctypes as C
import ctypes.util
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading


class AppError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True)


def object_or(raw, default=None):
    return json.loads(raw) if raw else default


SCHEMA = '''
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS connections (
    id TEXT PRIMARY KEY, fingerprint TEXT UNIQUE NOT NULL, remember INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS configs (
    id TEXT PRIMARY KEY, data TEXT NOT NULL, credential TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, mode TEXT NOT NULL, range TEXT NOT NULL,
    start INTEGER NOT NULL, end INTEGER NOT NULL, created_at INTEGER NOT NULL,
    connection_id TEXT REFERENCES connections(id), state TEXT NOT NULL, error TEXT,
    next_at REAL, analysis_id TEXT, request_key TEXT UNIQUE, request_hash TEXT
);
CREATE TABLE IF NOT EXISTS pages (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE, kind TEXT NOT NULL,
    state TEXT NOT NULL, offset TEXT NOT NULL DEFAULT '0', generation INTEGER NOT NULL DEFAULT 0,
    first_page TEXT, upstream_total INTEGER, visited TEXT NOT NULL DEFAULT '["0"]', error TEXT,
    PRIMARY KEY(run_id, kind)
);
CREATE TABLE IF NOT EXISTS works (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE, id TEXT NOT NULL,
    kind TEXT NOT NULL, data TEXT NOT NULL, seen INTEGER NOT NULL, included INTEGER NOT NULL,
    fetch_state TEXT NOT NULL, paragraphs TEXT, hash TEXT, error TEXT, fetched_at INTEGER,
    PRIMARY KEY(run_id,id)
);
CREATE TABLE IF NOT EXISTS analyses (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    config_id TEXT REFERENCES configs(id), model TEXT NOT NULL, version TEXT NOT NULL,
    created_at INTEGER NOT NULL, state TEXT NOT NULL, error TEXT, next_at REAL,
    used_tokens INTEGER NOT NULL DEFAULT 0, remote_consent INTEGER NOT NULL DEFAULT 0,
    aggregate_version TEXT, framework_id TEXT NOT NULL DEFAULT 'auto'
);
CREATE TABLE IF NOT EXISTS reports (
    analysis_id TEXT PRIMARY KEY REFERENCES analyses(id) ON DELETE CASCADE, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    analysis_id TEXT REFERENCES analyses(id) ON DELETE CASCADE, stage TEXT NOT NULL,
    target TEXT NOT NULL, input TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0, available_at REAL NOT NULL DEFAULT 0,
    claim TEXT, cost INTEGER NOT NULL DEFAULT 0, result TEXT, error TEXT,
    UNIQUE(run_id,stage,target)
);
CREATE INDEX IF NOT EXISTS jobs_queue ON jobs(state,available_at,stage);
CREATE INDEX IF NOT EXISTS jobs_analysis ON jobs(analysis_id,stage,state);
CREATE INDEX IF NOT EXISTS works_date ON works(run_id,included,kind);
CREATE TABLE IF NOT EXISTS issues (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE, stage TEXT NOT NULL,
    item TEXT NOT NULL, message TEXT NOT NULL, PRIMARY KEY(run_id,stage,item)
);
'''


class Database:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock_file = (self.root / 'app.lock').open('a')
        try:
            fcntl.flock(self.lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as problem:
            self.lock_file.close()
            raise AppError('这个数据目录已由另一个应用实例使用。', 409) from problem
        key_path = self.root / 'fingerprint.key'
        if not key_path.exists():
            with os.fdopen(os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as file:
                file.write(secrets.token_bytes(32))
        self.fingerprint_key = key_path.read_bytes()
        self.path = self.root / 'works.sqlite3'
        self.path.touch(mode=0o600, exist_ok=True)
        with self.tx() as db:
            db.executescript(SCHEMA)
        with self.tx(write=True) as db:
            columns = {row['name'] for row in db.execute('PRAGMA table_info(analyses)')}
            if 'framework_id' not in columns:
                db.execute("ALTER TABLE analyses ADD COLUMN framework_id TEXT NOT NULL DEFAULT 'auto'")

    @contextmanager
    def tx(self, write=False):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def fingerprint(self, raw):
        return hmac.new(self.fingerprint_key, raw.encode(), hashlib.sha256).hexdigest()

    def close(self):
        self.lock_file.close()


class MacKeychain:
    MISSING = -25300
    SERVICE = b'zhihu-works.local'

    def __init__(self):
        self.api = C.CDLL('/System/Library/Frameworks/Security.framework/Security')
        self.release = C.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation').CFRelease
        self.release.argtypes = [C.c_void_p]
        self.release.restype = None
        size, text, pointer = C.c_uint32, C.c_char_p, C.c_void_p
        self.api.SecKeychainFindGenericPassword.argtypes = [pointer, size, text, size, text, pointer, pointer, pointer]
        self.api.SecKeychainAddGenericPassword.argtypes = [pointer, size, text, size, text, size, text, pointer]
        self.api.SecKeychainItemModifyAttributesAndData.argtypes = [pointer, pointer, size, text]
        self.api.SecKeychainItemFreeContent.argtypes = [pointer, pointer]
        self.api.SecKeychainItemDelete.argtypes = [pointer]

    def _find(self, name, size=None, data=None, ref=None):
        account = name.encode()
        return self.api.SecKeychainFindGenericPassword(None, len(self.SERVICE), self.SERVICE,
                                                        len(account), account, size, data, ref)

    def get(self, name):
        size, data = C.c_uint32(), C.c_void_p()
        status = self._find(name, C.byref(size), C.byref(data))
        if status != 0:
            return None
        try:
            return C.string_at(data, size.value).decode()
        finally:
            self.api.SecKeychainItemFreeContent(None, data)

    def set(self, name, value):
        account, raw = name.encode(), value.encode()
        ref = C.c_void_p()
        status = self._find(name, ref=C.byref(ref))
        if status == self.MISSING:
            status = self.api.SecKeychainAddGenericPassword(None, len(self.SERVICE), self.SERVICE,
                                                            len(account), account, len(raw), raw, None)
        elif status == 0:
            try:
                status = self.api.SecKeychainItemModifyAttributesAndData(ref, None, len(raw), raw)
            finally:
                self.release(ref)
        if status:
            raise AppError('macOS 钥匙串无法保存凭证。可以选择仅在本次运行中使用。', 503)

    def delete(self, name):
        ref = C.c_void_p()
        status = self._find(name, ref=C.byref(ref))
        if status == self.MISSING:
            return
        if status == 0:
            try:
                status = self.api.SecKeychainItemDelete(ref)
            finally:
                self.release(ref)
        if status:
            raise AppError('macOS 钥匙串无法删除凭证。', 503)


class SecretTool:
    def __init__(self, executable):
        self.executable = executable

    def call(self, method, name, value=None):
        args = [self.executable, method]
        if method == 'store':
            args.append('--label=知乎创作回顾')
        try:
            return subprocess.run(args + ['zhihu-works', name], input=value, capture_output=True,
                                  text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired) as problem:
            raise AppError('系统凭证库暂时不可用。', 503) from problem

    def get(self, name):
        result = self.call('lookup', name)
        return result.stdout.removesuffix('\n') if result.returncode == 0 else None

    def set(self, name, value):
        if self.call('store', name, value).returncode:
            raise AppError('系统凭证库无法保存凭证。', 503)

    def delete(self, name):
        if self.get(name) and self.call('clear', name).returncode:
            raise AppError('系统凭证库无法删除凭证。', 503)


class Vault:
    def __init__(self, backend=None):
        if backend is None and sys.platform == 'darwin':
            backend = MacKeychain()
        elif backend is None and (executable := shutil.which('secret-tool')):
            backend = SecretTool(executable)
        self.backend = backend
        self.memory = {}
        self.lock = threading.RLock()

    def get(self, name, persistent=True):
        with self.lock:
            if name in self.memory:
                return self.memory[name]
            if not self.backend or not persistent:
                return None
            try:
                return self.backend.get(name)
            except AppError:
                return None

    def set(self, name, raw, persist=True):
        with self.lock:
            if persist:
                if not self.backend:
                    raise AppError('当前系统没有可用的凭证库。请使用仅本次运行。', 503)
                self.backend.set(name, raw)
            else:
                if self.backend and self.backend.get(name) is not None:
                    self.backend.delete(name)
            self.memory[name] = raw

    def delete(self, name):
        with self.lock:
            if self.backend:
                self.backend.delete(name)
            self.memory.pop(name, None)
