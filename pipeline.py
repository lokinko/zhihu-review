"""Durable synchronization and parallel analysis for the local workspace."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import partial
import hashlib
import hmac
from queue import Empty, SimpleQueue
import threading
import time
from uuid import uuid4

from analysis_agent import (ANNUAL_LONGFORM_PROMPT_VERSION, ARTICLE_PROMPT_VERSION, AnalysisAgent,
                            AgentError, INSIGHT_PROMPT_VERSION, LEGACY_PROMPT_VERSION, PROMPT_VERSION,
                            SCHEMA_VERSION, TIMELINE_PROMPT_VERSION, chunk_paragraphs, estimate_request,
                            is_remote, normalize_html, validate_config)
from frameworks import (AUTO_FRAMEWORK, build_overall_input, build_plan_input, build_section_input,
                        get_framework, is_valid_framework_id, list_frameworks)
from storage import AppError, Database, Vault, dump, object_or
from zhihu_source import DemoSource, SourceError, ZhihuSource, normalize_item


BEIJING = timezone(timedelta(hours=8), 'Asia/Shanghai')
KINDS = ('answer', 'article')
SYNC = ('list', 'verify', 'fetch')
MODEL = ('chunk', 'work', 'group', 'plan', 'section', 'overall')
ACTIVE = {'queued', 'running'}
DONE = {'complete', 'partial', 'failed', 'cancelled'}
DEMO_CONFIG = {'base_url': 'http://127.0.0.1', 'model': '样例分析', 'timeout': 10,
               'concurrency': 3, 'provider': 'custom'}
ZHIDA_CREDENTIAL = 'connected-zhihu'


def uid():
    return uuid4().hex


def digest(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


def normalize_key(value):
    if not isinstance(value, str) or not (raw := value.strip()) or len(raw) > 4096:
        raise AppError('请填写有效的凭证。')
    if any(not 33 <= ord(letter) <= 126 for letter in raw):
        raise AppError('凭证中含有无效字符。')
    return raw


def window(mode, now=None):
    end = int(time.time() if now is None else now)
    date = datetime.fromtimestamp(end, BEIJING)
    if mode == 'year_to_date':
        start = date.replace(month=1, day=1, hour=0, minute=0, second=0)
    elif mode == 'rolling_year':
        day = 28 if date.month == 2 and date.day == 29 else date.day
        start = date.replace(year=date.year - 1, day=day)
    else:
        raise AppError('请选择今年以来或近一年。')
    return int(start.timestamp()), end


def next_day():
    tomorrow = datetime.now(BEIJING).date() + timedelta(days=1)
    return datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=BEIJING).timestamp()


def published_on(timestamp):
    return datetime.fromtimestamp(timestamp, BEIJING).date().isoformat()


def analysis_prompt_version(analysis):
    config_id = analysis['config_id'] or 'demo'
    for version in (LEGACY_PROMPT_VERSION, TIMELINE_PROMPT_VERSION, INSIGHT_PROMPT_VERSION,
                    ARTICLE_PROMPT_VERSION, ANNUAL_LONGFORM_PROMPT_VERSION):
        if analysis['version'] == digest([config_id, version, SCHEMA_VERSION]):
            return version
    return PROMPT_VERSION


def cursor_moves_back(current, following):
    if not all(x.isascii() and x.isdecimal() for x in (current, following)):
        return False
    left, right = (x.lstrip('0') or '0' for x in (current, following))
    return (len(right), right) <= (len(left), left)


def visible_work(row):
    info = object_or(row['data'])
    return {key: info[key] for key in ('id', 'kind', 'title', 'url', 'created_at',
                                       'likes', 'comments', 'favorites')}


def summary_job(db, analysis_id, work_id):
    return db.execute("SELECT * FROM jobs WHERE analysis_id=? AND stage='work' AND target=?",
                      (analysis_id, f'{analysis_id}/{work_id}')).fetchone()


def enqueue(db, run_id, stage, target, payload, analysis_id=None, copy_result=None):
    db.execute('''INSERT OR IGNORE INTO jobs(run_id,analysis_id,stage,target,input,state,result)
                  VALUES(?,?,?,?,?,?,?)''',
               (run_id, analysis_id, stage, target, dump(payload),
                'complete' if copy_result is not None else 'queued', copy_result))


class Engine:
    def __init__(self, root, *, vault=None, source_factory=ZhihuSource, agent_factory=AnalysisAgent):
        self.store = Database(root)
        self.vault = vault or Vault()
        self.source_factory = source_factory
        self.agent_factory = agent_factory
        self.sync_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix='zhihu')
        self.agent_pool = ThreadPoolExecutor(max_workers=12, thread_name_prefix='analysis')
        self.futures = {}
        self.quota_pending = {}
        self.quotas = {}
        self.quota_refreshes = SimpleQueue()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.settings_lock = threading.RLock()
        with self.store.tx(write=True) as db:
            db.execute('''UPDATE analyses SET used_tokens=used_tokens+
                          coalesce((SELECT sum(cost) FROM jobs WHERE analysis_id=analyses.id AND state='running'),0)''')
            db.execute("UPDATE jobs SET state='queued',claim=NULL,cost=0 WHERE state='running'")
            db.execute("UPDATE runs SET state='queued' WHERE state='running'")
            db.execute("UPDATE analyses SET state='queued',error=NULL,next_at=NULL WHERE state IN ('running','waiting_budget')")
            db.execute("DELETE FROM settings WHERE name LIKE 'budget/%'")
        self.worker = threading.Thread(target=self.loop, name='coordinator', daemon=True)
        self.worker.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.worker.join()
        self.sync_pool.shutdown(wait=True, cancel_futures=True)
        self.agent_pool.shutdown(wait=True, cancel_futures=True)
        self.store.close()

    def get_connection(self, db=None):
        if db is None:
            with self.store.tx() as connection:
                return self.get_connection(connection)
        row = db.execute('SELECT * FROM connections WHERE active=1').fetchone()
        if row is None:
            return None
        return {'id': row['id'], 'remember': bool(row['remember']),
                'available': bool(self.vault.get('zhihu/' + row['id'], bool(row['remember'])))}

    def connect(self, body, requested_id=None):
        raw = normalize_key(body.get('secret'))
        remember = body.get('remember') is True
        fingerprint = self.store.fingerprint(raw)
        with self.settings_lock:
            with self.store.tx() as db:
                match = db.execute('SELECT * FROM connections WHERE fingerprint=?', (fingerprint,)).fetchone()
            if requested_id and (not match or not hmac.compare_digest(match['id'], requested_id)):
                raise AppError('凭证与这次导入原有的知乎连接不匹配。', 409)
            try:
                source = self.source_factory(raw)
                balances = source.quota()
                if balances.get('user_data', 0) > 0:
                    source.validate()
            except SourceError as error:
                raise AppError(error.message, 401 if error.kind == 'auth' else 502) from error
            pk = match['id'] if match else uid()
            self.vault.set('zhihu/' + pk, raw, remember)
            with self.store.tx(write=True) as db:
                db.execute('UPDATE connections SET active=0')
                db.execute('''INSERT INTO connections(id,fingerprint,remember,active) VALUES(?,?,?,1)
                              ON CONFLICT(id) DO UPDATE SET remember=excluded.remember,active=1''',
                           (pk, fingerprint, int(remember)))
                db.execute("UPDATE runs SET state='queued',error=NULL,next_at=NULL WHERE connection_id=? AND state='waiting_credential'", (pk,))
                db.execute('''UPDATE analyses SET state='queued',error=NULL,next_at=NULL WHERE state='waiting_model'
                              AND run_id IN (SELECT id FROM runs WHERE connection_id=?)
                              AND config_id IN (SELECT id FROM configs WHERE credential=?)''',
                           (pk, ZHIDA_CREDENTIAL))
                self.quota_refreshes.put(pk)
        self.wake.set()
        return self.get_connection()

    def disconnect(self, connection_id):
        with self.settings_lock, self.store.tx(write=True) as db:
            row = db.execute('SELECT id FROM connections WHERE id=?', (connection_id,)).fetchone()
            if not row:
                raise AppError('找不到这个知乎连接。', 404)
            self.vault.delete('zhihu/' + connection_id)
            db.execute('UPDATE connections SET active=0,remember=0 WHERE id=?', (connection_id,))
            active = db.execute("SELECT id FROM runs WHERE connection_id=? AND state IN ('queued','running','waiting_quota')", (connection_id,)).fetchall()
            for run in active:
                self.reset_claims(db, run['id'], None, stages=SYNC)
            db.execute("UPDATE runs SET state='waiting_credential',error=NULL,next_at=NULL WHERE connection_id=? AND state IN ('queued','running','waiting_quota')", (connection_id,))
            analyses = db.execute('''SELECT a.run_id,a.id FROM analyses AS a JOIN runs AS r ON r.id=a.run_id
                                     JOIN configs AS c ON c.id=a.config_id WHERE r.connection_id=? AND c.credential=?
                                     AND a.state IN ('queued','running','waiting_input')''', (connection_id, ZHIDA_CREDENTIAL)).fetchall()
            for analysis in analyses:
                self.suspend_analysis(db, analysis['run_id'], analysis['id'], 'waiting_model', '请重新连接此任务的知乎账号。')
        self.wake.set()

    def config_row(self, db):
        return db.execute('''SELECT configs.* FROM configs JOIN settings ON settings.value=configs.id
                             WHERE settings.name='current_config' ''').fetchone()

    def config(self, db=None):
        if db is None:
            with self.store.tx() as connection:
                return self.config(connection)
        row = self.config_row(db)
        if not row:
            return None
        config = validate_config(object_or(row['data']))
        if row['credential'] == ZHIDA_CREDENTIAL:
            connection = self.get_connection(db)
            has_key = bool(connection and connection['available'])
        else:
            has_key = bool(self.vault.get(row['credential']))
        return {'id': row['id'], **config, 'has_key': has_key}

    def connection_secret(self, db, connection_id=None):
        if connection_id:
            row = db.execute('SELECT id,remember FROM connections WHERE id=?', (connection_id,)).fetchone()
        else:
            row = db.execute('SELECT id,remember FROM connections WHERE active=1').fetchone()
        return self.vault.get('zhihu/' + row['id'], bool(row['remember'])) if row else None

    def supplied_key(self, db, config, body):
        key = body.get('api_key')
        if key:
            return normalize_key(key)
        if body.get('clear_key') is True:
            return ''
        row = db.execute('''SELECT credential FROM configs WHERE credential<>? AND json_extract(data,'$.base_url')=?
                            ORDER BY rowid DESC LIMIT 1''', (ZHIDA_CREDENTIAL, config['base_url'])).fetchone()
        if row:
            return self.vault.get(row['credential']) or ''
        return ''

    def save_model(self, body):
        config = validate_config(body)
        with self.settings_lock, self.store.tx(write=True) as db:
            old = self.config_row(db)
            if config['provider'] == 'zhida':
                credential = ZHIDA_CREDENTIAL
                secret = self.connection_secret(db)
                if not secret:
                    raise AppError('请先连接知乎，直答会使用同一个 Access Secret。', 409)
            else:
                same_endpoint = db.execute('''SELECT credential FROM configs WHERE credential<>?
                        AND json_extract(data,'$.base_url')=? ORDER BY rowid DESC LIMIT 1''',
                                           (ZHIDA_CREDENTIAL, config['base_url'])).fetchone()
                credential = same_endpoint['credential'] if same_endpoint else 'model/' + uid()
                secret = self.supplied_key(db, config, body)
                if is_remote(config) and not secret:
                    raise AppError('远程推理 API 需要 API Key。')
                if body.get('api_key'):
                    self.vault.set(credential, secret, body.get('remember_key', True) is not False)
                elif body.get('clear_key') is True:
                    self.vault.delete(credential)
            if old and validate_config(object_or(old['data'])) == config:
                config_id = old['id']
            else:
                config_id = uid()
                db.execute('INSERT INTO configs VALUES(?,?,?,?)', (config_id, dump(config), credential, int(time.time())))
            db.execute("INSERT INTO settings VALUES('current_config',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (config_id,))
            if credential != ZHIDA_CREDENTIAL and (secret or not is_remote(config)):
                db.execute("UPDATE analyses SET state='queued',error=NULL WHERE state='waiting_model' AND config_id IN (SELECT id FROM configs WHERE credential=?)", (credential,))
        self.wake.set()
        return self.config()

    def test_model(self, body):
        config = validate_config(body)
        with self.store.tx() as db:
            secret = self.connection_secret(db) if config['provider'] == 'zhida' else self.supplied_key(db, config, body)
        if is_remote(config) and not secret:
            if config['provider'] == 'zhida':
                raise AppError('请先连接知乎，以使用直答。', 409)
            raise AppError('远程推理 API 需要 API Key。')
        self.agent_factory(config, secret).test()

    def clear_model(self):
        with self.settings_lock, self.store.tx(write=True) as db:
            for row in db.execute('SELECT DISTINCT credential FROM configs WHERE credential<>?', (ZHIDA_CREDENTIAL,)):
                self.vault.delete(row['credential'])
            db.execute("DELETE FROM settings WHERE name='current_config'")
            analyses = db.execute("SELECT id,run_id FROM analyses WHERE config_id IS NOT NULL AND state IN ('queued','running')").fetchall()
            for analysis in analyses:
                self.reset_claims(db, analysis['run_id'], analysis['id'], stages=MODEL)
                db.execute("UPDATE analyses SET state='waiting_model',error='推理凭证已清除。' WHERE id=?", (analysis['id'],))
        self.wake.set()

    def make_analysis(self, db, run, consent, framework_id=AUTO_FRAMEWORK):
        framework_id = framework_id or AUTO_FRAMEWORK
        if not is_valid_framework_id(framework_id):
            raise AppError('请选择有效的年终总结框架。')
        analysis_id = uid()
        config = self.config_row(db) if run['mode'] == 'real' else None
        if run['mode'] == 'real' and config is None:
            raise AppError('请先设置推理 API。', 409)
        data = validate_config(object_or(config['data'])) if config else DEMO_CONFIG
        if config and data['provider'] == 'zhida' and not self.connection_secret(db, run['connection_id']):
            raise AppError('请重新连接此任务的知乎账号，再使用直答。', 409)
        if config and is_remote(data) and consent is not True:
            raise AppError('请确认将本次待分析文本发送到配置的推理服务。', 409)
        version = digest([config['id'] if config else 'demo', PROMPT_VERSION, SCHEMA_VERSION])
        db.execute('''INSERT INTO analyses(id,run_id,config_id,model,version,created_at,state,remote_consent,framework_id)
                      VALUES(?,?,?,?,?,?,?,?,?)''', (analysis_id, run['id'], config['id'] if config else None,
                      data['model'], version, int(time.time()), 'queued', int(consent is True), framework_id))
        db.execute('UPDATE runs SET analysis_id=? WHERE id=?', (analysis_id, run['id']))
        return analysis_id

    def new_run(self, body, request_key=None):
        mode = body.get('mode', 'real')
        extent = body.get('range', 'year_to_date')
        framework_id = body.get('framework_id') or AUTO_FRAMEWORK
        if mode not in ('real', 'demo'):
            raise AppError('未知的导入模式。')
        if not is_valid_framework_id(framework_id):
            raise AppError('请选择有效的年终总结框架。')
        start, end = window(extent)
        consent = body.get('remote_consent') is True
        request_hash = digest([mode, extent, consent, framework_id])
        with self.store.tx(write=True) as db:
            if request_key:
                previous = db.execute('SELECT * FROM runs WHERE request_key=?', (request_key,)).fetchone()
                if previous:
                    if previous['request_hash'] != request_hash:
                        raise AppError('此请求标识已用于不同的导入参数。', 409)
                    return self.view_run(db, previous)
            connection = self.get_connection(db) if mode == 'real' else None
            if mode == 'real' and (not connection or not connection['available']):
                raise AppError('请先连接自己的知乎账号。', 409)
            run_id = uid()
            db.execute('''INSERT INTO runs(id,mode,range,start,end,created_at,connection_id,state,request_key,request_hash)
                          VALUES(?,?,?,?,?,?,?,?,?,?)''', (run_id, mode, extent, start, end, end,
                          connection['id'] if connection else None, 'queued', request_key, request_hash))
            for kind in KINDS:
                db.execute("INSERT INTO pages(run_id,kind,state) VALUES(?,?,'listing')", (run_id, kind))
                enqueue(db, run_id, 'list', kind + '/0/0', {'kind': kind, 'offset': '0', 'generation': 0})
            run = self.must_run(db, run_id)
            if mode == 'demo' or self.config_row(db) is not None:
                self.make_analysis(db, run, consent, framework_id)
            result = self.view_run(db, self.must_run(db, run_id))
        self.wake.set()
        return result

    def new_analysis(self, run_id, body):
        with self.store.tx(write=True) as db:
            result = self.make_analysis(db, self.must_run(db, run_id), body.get('remote_consent'),
                                        body.get('framework_id') or AUTO_FRAMEWORK)
        self.wake.set()
        return result

    def must_run(self, db, run_id):
        run = db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
        if not run:
            raise AppError('找不到这个导入任务。', 404)
        return run

    def must_analysis(self, db, run_id, analysis_id):
        row = db.execute('SELECT * FROM analyses WHERE run_id=? AND id=?', (run_id, analysis_id)).fetchone()
        if not row:
            raise AppError('找不到这个分析版本。', 404)
        return row

    def reset_claims(self, db, run_id, analysis_id, stages, excluded_job=None):
        marks = ','.join('?' for _ in stages)
        criteria = f"run_id=? AND analysis_id IS ? AND state='running' AND stage IN ({marks})"
        params = (run_id, analysis_id, *stages)
        if analysis_id:
            cost = db.execute(f'SELECT coalesce(sum(cost),0) FROM jobs WHERE {criteria} AND id IS NOT ?',
                              (*params, excluded_job)).fetchone()[0]
            db.execute('UPDATE analyses SET used_tokens=used_tokens+? WHERE id=?', (cost,analysis_id))
        db.execute(f"UPDATE jobs SET state='queued',claim=NULL,cost=0 WHERE {criteria}", params)

    def action(self, run_id, action, analysis_id=None, work_id=None):
        if action not in ('pause', 'cancel', 'resume'):
            raise AppError('未知的任务操作。', 404)
        with self.store.tx(write=True) as db:
            run = self.must_run(db, run_id)
            if analysis_id:
                analysis = self.must_analysis(db, run_id, analysis_id)
                if action == 'resume':
                    self.resume_analysis(db, run, analysis, work_id)
                else:
                    if analysis['state'] not in DONE:
                        self.reset_claims(db, run_id, analysis_id, MODEL)
                        db.execute('UPDATE analyses SET state=?,error=NULL,next_at=NULL WHERE id=?',
                                   ('paused' if action == 'pause' else 'cancelled', analysis_id))
            elif action == 'resume':
                self.resume_sync(db, run)
            elif run['state'] not in DONE:
                self.reset_claims(db, run_id, None, SYNC)
                db.execute('UPDATE runs SET state=?,error=NULL,next_at=NULL WHERE id=?',
                           ('paused' if action == 'pause' else 'cancelled', run_id))
                if action == 'cancel':
                    for row in db.execute("SELECT id FROM analyses WHERE run_id=? AND state NOT IN ('complete','partial','failed','cancelled')", (run_id,)).fetchall():
                        self.reset_claims(db, run_id, row['id'], MODEL)
                        db.execute("UPDATE analyses SET state='cancelled',error=NULL,next_at=NULL WHERE id=?", (row['id'],))
        self.wake.set()

    def resume_sync(self, db, run):
        if run['state'] in ('complete', 'cancelled'):
            raise AppError('这个导入已结束。可以创建新任务。', 409)
        if run['state'] in ACTIVE:
            return
        db.execute("UPDATE runs SET state='queued',error=NULL,next_at=NULL WHERE id=?", (run['id'],))
        for page in db.execute("SELECT * FROM pages WHERE run_id=? AND state='failed'", (run['id'],)).fetchall():
            self.restart_page(db, run['id'], page)
        failures = db.execute("SELECT id FROM works WHERE run_id=? AND included=1 AND fetch_state='failed'", (run['id'],)).fetchall()
        for row in failures:
            db.execute("UPDATE works SET fetch_state='queued',error=NULL WHERE run_id=? AND id=?", (run['id'], row['id']))
            db.execute("UPDATE jobs SET state='queued',attempts=0,error=NULL,available_at=0 WHERE run_id=? AND stage='fetch' AND target=?", (run['id'], row['id']))
        db.execute("DELETE FROM issues WHERE run_id=? AND stage='quota'", (run['id'],))
        if run['analysis_id']:
            db.execute("UPDATE analyses SET state='queued',error=NULL WHERE id=? AND state='partial'", (run['analysis_id'],))
            db.execute("DELETE FROM reports WHERE analysis_id=? AND EXISTS(SELECT 1 FROM analyses WHERE id=? AND state='queued')",
                       (run['analysis_id'], run['analysis_id']))

    def resume_analysis(self, db, run, analysis, work_id):
        analysis_id = analysis['id']
        if analysis['state'] in ('complete', 'cancelled'):
            raise AppError('这个分析已结束。可以创建新分析版本。', 409)
        if work_id:
            if not isinstance(work_id, str):
                raise AppError('作品标识无效。')
            exists = db.execute('SELECT 1 FROM works WHERE run_id=? AND id=? AND included=1', (run['id'], work_id)).fetchone()
            if not exists:
                raise AppError('当前导入中没有这篇作品。', 404)
        db.execute('DELETE FROM reports WHERE analysis_id=?', (analysis_id,))
        if work_id:
            db.execute("UPDATE analyses SET state='queued',error=NULL,next_at=NULL,aggregate_version=NULL WHERE id=?", (analysis_id,))
            db.execute("DELETE FROM jobs WHERE analysis_id=? AND stage IN ('group','plan','section','overall')", (analysis_id,))
            target = analysis_id + '/' + work_id
            db.execute("UPDATE jobs SET state='queued',attempts=0,error=NULL,available_at=0 WHERE analysis_id=? AND (target=? OR substr(target,1,?)=?) AND state='failed'",
                       (analysis_id, target, len(target) + 1, target + '/'))
            return
        failed_stages = {row['stage'] for row in db.execute(
            "SELECT DISTINCT stage FROM jobs WHERE analysis_id=? AND state='failed'", (analysis_id,))}
        if not failed_stages or failed_stages & {'chunk', 'work'}:
            db.execute("UPDATE analyses SET state='queued',error=NULL,next_at=NULL,aggregate_version=NULL WHERE id=?", (analysis_id,))
            db.execute("DELETE FROM jobs WHERE analysis_id=? AND stage IN ('group','plan','section','overall')", (analysis_id,))
        elif 'group' in failed_stages:
            db.execute("UPDATE analyses SET state='queued',error=NULL,next_at=NULL WHERE id=?", (analysis_id,))
            db.execute("DELETE FROM jobs WHERE analysis_id=? AND stage IN ('plan','section','overall')", (analysis_id,))
        elif 'plan' in failed_stages:
            db.execute("UPDATE analyses SET state='queued',error=NULL,next_at=NULL WHERE id=?", (analysis_id,))
            db.execute("DELETE FROM jobs WHERE analysis_id=? AND stage IN ('section','overall')", (analysis_id,))
        elif 'section' in failed_stages:
            db.execute("UPDATE analyses SET state='queued',error=NULL,next_at=NULL WHERE id=?", (analysis_id,))
            db.execute("DELETE FROM jobs WHERE analysis_id=? AND stage='overall'", (analysis_id,))
        else:
            db.execute("UPDATE analyses SET state='queued',error=NULL,next_at=NULL WHERE id=?", (analysis_id,))
        db.execute("UPDATE jobs SET state='queued',attempts=0,error=NULL,available_at=0 WHERE analysis_id=? AND state='failed'", (analysis_id,))

    def delete_run(self, run_id):
        with self.store.tx(write=True) as db:
            self.must_run(db, run_id)
            db.execute('DELETE FROM runs WHERE id=?', (run_id,))
        self.wake.set()

    def report_stats(self, db, run, summaries):
        monthly = {}
        day = datetime.fromtimestamp(run['start'], BEIJING).replace(day=1, hour=0, minute=0, second=0)
        while day.timestamp() < run['end']:
            monthly[day.strftime('%Y-%m')] = {'answers': 0, 'articles': 0}
            day = (day + timedelta(days=32)).replace(day=1)
        counts = Counter()
        for row in db.execute('''SELECT kind,count(*) AS amount,
                                         strftime('%Y-%m',json_extract(data,'$.created_at'),'unixepoch','+8 hours') AS month
                                  FROM works WHERE run_id=? AND included=1 GROUP BY month,kind''', (run['id'],)):
            label = 'answers' if row['kind'] == 'answer' else 'articles'
            counts[label] += row['amount']
            monthly.setdefault(row['month'], {'answers': 0, 'articles': 0})[label] += row['amount']
        topics = Counter()
        labels = {}
        for summary in summaries.values():
            for key, text in {self.topic_key(topic): topic for topic in summary.get('topics', [])}.items():
                topics[key] += 1
                labels.setdefault(key, text)
        return {'answers': counts['answers'], 'articles': counts['articles'],
                'monthly': [{'month': month, **nums} for month, nums in monthly.items()],
                'topics': [{'label': labels[key], 'count': count} for key, count in topics.most_common()]}

    @staticmethod
    def topic_key(topic):
        return ''.join(topic.split()).casefold()

    def works(self, db, run_id):
        return db.execute('SELECT * FROM works WHERE run_id=? AND included=1 ORDER BY id', (run_id,)).fetchall()

    def summary_rows(self, db, analysis_id):
        return {row['target'].split('/', 1)[1]: row for row in db.execute(
            "SELECT * FROM jobs WHERE analysis_id=? AND stage='work'", (analysis_id,)).fetchall()}

    @staticmethod
    def counts(works, summaries):
        return {'discovered': len(works),
                'fetched': sum(row['fetch_state'] == 'complete' for row in works),
                'analyzed': sum(row['id'] in summaries and summaries[row['id']]['state'] == 'complete' for row in works),
                'failed': sum(row['fetch_state'] in ('failed', 'unavailable') or
                              (row['id'] in summaries and summaries[row['id']]['state'] == 'failed') for row in works)}

    @staticmethod
    def cache_stats(db, analysis_id):
        if not analysis_id:
            return {'hit_jobs': 0, 'total_jobs': 0, 'llm_jobs': 0,
                    'work_hits': 0, 'work_total': 0, 'group_hits': 0, 'group_total': 0, 'hit_rate': 0.0}
        rows = db.execute('''SELECT stage,
                                    COUNT(*) AS total,
                                    SUM(CASE WHEN state='complete' AND attempts=0 THEN 1 ELSE 0 END) AS hits,
                                    SUM(CASE WHEN attempts>0 THEN 1 ELSE 0 END) AS llm
                             FROM jobs WHERE analysis_id=? GROUP BY stage''', (analysis_id,)).fetchall()
        total_jobs = sum(row['total'] for row in rows)
        hit_jobs = sum(row['hits'] or 0 for row in rows)
        llm_jobs = sum(row['llm'] or 0 for row in rows)
        by_stage = {row['stage']: row for row in rows}
        work_row = by_stage.get('work')
        group_row = by_stage.get('group')
        return {
            'hit_jobs': hit_jobs,
            'total_jobs': total_jobs,
            'llm_jobs': llm_jobs,
            'work_hits': (work_row['hits'] or 0) if work_row else 0,
            'work_total': work_row['total'] if work_row else 0,
            'group_hits': (group_row['hits'] or 0) if group_row else 0,
            'group_total': group_row['total'] if group_row else 0,
            'hit_rate': round(hit_jobs / total_jobs, 4) if total_jobs else 0.0,
        }

    def view_run(self, db, run):
        analysis = self.must_analysis(db, run['id'], run['analysis_id']) if run['analysis_id'] else None
        totals = db.execute(
            'SELECT COUNT(*) AS count, COALESCE(SUM(used_tokens), 0) AS total_tokens FROM analyses WHERE run_id=?',
            (run['id'],),
        ).fetchone()
        state = run['state']
        return {**{key: run[key] for key in ('id', 'mode', 'range', 'start', 'end', 'created_at', 'analysis_id')},
                'state': state, 'analysis_state': analysis['state'] if analysis else 'idle',
                'error': run['error'] or (analysis['error'] if analysis else None),
                'next_at': run['next_at'] or (analysis['next_at'] if analysis else None),
                'connection_id': run['connection_id'],
                'model': analysis['model'] if analysis else None,
                'framework_id': analysis['framework_id'] if analysis else None,
                'used_tokens': analysis['used_tokens'] if analysis else 0,
                'total_tokens': totals['total_tokens'] if totals else 0,
                'analysis_count': totals['count'] if totals else 0,
                'cache': self.cache_stats(db, run['analysis_id']),
                **self.counts(self.works(db, run['id']), self.summary_rows(db, run['analysis_id']))}

    def runs(self, db=None):
        if db is None:
            with self.store.tx() as connection:
                return self.runs(connection)
        return [self.view_run(db, row) for row in db.execute('SELECT * FROM runs ORDER BY created_at DESC,rowid DESC')]

    def run_details(self, run_id, *, include_works=False):
        with self.store.tx() as db:
            run = self.must_run(db, run_id)
            works = self.works(db, run_id)
            state = self.summary_rows(db, run['analysis_id'])
            pages = [dict(row) for row in db.execute('SELECT kind,state,error FROM pages WHERE run_id=? ORDER BY kind', (run_id,))]
            issues = [{'stage': row['stage'], 'message': row['message'], 'work_id': None, 'title': None}
                      for row in db.execute('SELECT * FROM issues WHERE run_id=? ORDER BY stage,item', (run_id,))]
            issues += [{'stage': 'list', 'message': page['error'], 'work_id': None, 'title': '回答' if page['kind'] == 'answer' else '文章'}
                       for page in pages if page['error']]
            for row in works:
                summary = state.get(row['id'])
                if row['error'] or (summary and summary['error']):
                    issues.append({'stage': 'fetch' if row['error'] else 'analysis',
                                   'message': row['error'] or summary['error'], 'work_id': row['id'],
                                   'title': object_or(row['data'])['title']})
            analyses = db.execute('SELECT id,model,state,created_at,used_tokens,error,framework_id FROM analyses WHERE run_id=? ORDER BY created_at DESC,rowid DESC', (run_id,)).fetchall()
            result = {'run': self.view_run(db, run), 'pages': pages, 'issues': issues,
                      'analyses': [{**dict(row), 'cache': self.cache_stats(db, row['id'])} for row in analyses]}
            if include_works:
                result['works'] = self.work_entries(works, state)
            return result

    def analysis_details(self, run_id, analysis_id):
        with self.store.tx() as db:
            a = dict(self.must_analysis(db, run_id, analysis_id))
            stages = [dict(row) for row in db.execute('SELECT stage,state,count(*) AS count FROM jobs WHERE analysis_id=? GROUP BY stage,state', (analysis_id,))]
            return {key: a[key] for key in ('id','state','model','version','error','used_tokens','created_at','config_id','framework_id')} | {'stages': stages, 'cache': self.cache_stats(db, analysis_id), **self.counts(self.works(db, run_id), self.summary_rows(db, analysis_id))}

    def work_details(self, run_id, work_id, analysis_id=None):
        with self.store.tx() as db:
            run = self.must_run(db, run_id)
            analysis_id = analysis_id or run['analysis_id']
            historical_work = False
            if analysis_id:
                self.must_analysis(db, run_id, analysis_id)
                snapshot = db.execute('SELECT payload FROM reports WHERE analysis_id=?', (analysis_id,)).fetchone()
                if snapshot:
                    historical_work = any(item['id'] == work_id for item in object_or(snapshot['payload'])['works'])
            work = db.execute('SELECT * FROM works WHERE run_id=? AND id=? AND (included=1 OR ?)',
                              (run_id, work_id, historical_work)).fetchone()
            if work is None:
                raise AppError('找不到这篇作品。', 404)
            job = summary_job(db, analysis_id, work_id)
            summary = object_or(job['result'], {}) if job else {}
            return {**visible_work(work), 'paragraphs': object_or(work['paragraphs'], []),
                    'summary': summary.get('summary'), 'findings': summary.get('findings', []),
                    'topics': summary.get('topics', []), 'angle': summary.get('angle'),
                    'reader_value': summary.get('reader_value'), 'fetch_state': work['fetch_state'],
                    'analysis_state': job['state'] if job else 'idle', 'mode': run['mode'],
                    'error': work['error'] or (job['error'] if job else None)}

    def aggregate_output(self, db, analysis_id, stage):
        return [(object_or(row['input']), object_or(row['result'])) for row in db.execute(
            'SELECT * FROM jobs WHERE analysis_id=? AND stage=? AND state=? ORDER BY id',
            (analysis_id, stage, 'complete'))]

    def merged_groups(self, db, analysis_id):
        merged = {}
        for inputs, result in self.aggregate_output(db, analysis_id, 'group'):
            key = (inputs['kind'], inputs['label'])
            merged.setdefault(key, []).extend(result['findings'])
        return [{'kind': kind, 'label': label, 'findings': findings} for (kind,label),findings in merged.items()]

    def report(self, run_id, analysis_id=None):
        with self.store.tx() as db:
            run = self.must_run(db, run_id)
            analysis_id = analysis_id or run['analysis_id']
            analysis = self.must_analysis(db, run_id, analysis_id) if analysis_id else None
            snapshot = db.execute('SELECT payload FROM reports WHERE analysis_id=?', (analysis_id,)).fetchone()
            return object_or(snapshot['payload']) if snapshot else self.build_report(db, run, analysis)

    def completed_sections(self, db, analysis_id):
        rows = db.execute(
            "SELECT result FROM jobs WHERE analysis_id=? AND stage='section' AND state='complete' ORDER BY target",
            (analysis_id,)).fetchall()
        return [object_or(row['result']) for row in rows]

    def build_report(self, db, run, analysis):
        analysis_id = analysis['id'] if analysis else None
        works = self.works(db, run['id'])
        if not works and run['state'] in ACTIVE:
            return None
        jobs = self.summary_rows(db, analysis_id)
        summaries = {work_id: object_or(row['result']) for work_id, row in jobs.items() if row['state'] == 'complete'}
        overall = self.aggregate_output(db, analysis_id, 'overall')
        final = overall[-1][1] if overall else {}
        coverage = {**self.counts(works, jobs), 'complete': run['state'] == 'complete' and bool(analysis and analysis['state'] == 'complete')}
        base = {
            'groups': self.merged_groups(db, analysis_id), 'stats': self.report_stats(db, run, summaries),
            'coverage': coverage, 'works': self.work_entries(works, jobs, summaries),
            'model': analysis['model'] if analysis else None,
            'mode': run['mode'], 'range': run['range'], 'start': run['start'], 'end': run['end'],
            'analysis_id': analysis_id, 'state': analysis['state'] if analysis else run['state'],
        }
        plan_rows = self.aggregate_output(db, analysis_id, 'plan') if analysis_id else []
        sections = self.completed_sections(db, analysis_id) if analysis_id else []
        if plan_rows or sections or 'preface' in final:
            plan_result = plan_rows[-1][1] if plan_rows else {}
            preface = final.get('preface', [])
            epilogue = final.get('epilogue', [])
            overview = [*preface, *(para for sec in sections for para in sec.get('paragraphs', [])), *epilogue]
            fw_info = None
            if plan_result.get('framework_id'):
                fw = get_framework(plan_result['framework_id'])
                raw_reason = plan_result.get('framework_reason', '')
                if raw_reason and fw.id in raw_reason:
                    raw_reason = raw_reason.replace(fw.id, f'「{fw.name}」')
                fw_info = {'id': fw.id, 'name': fw.name, 'tagline': fw.tagline,
                           'reason': raw_reason}
            return {
                'format': 'annual_longform',
                'title': final.get('title') or (f'年度{fw_info["name"]}' if fw_info else '年度创作回顾'),
                'subtitle': final.get('subtitle', ''),
                'keywords': plan_result.get('keywords', []),
                'trend_summary': plan_result.get('trend_summary', ''),
                'framework': fw_info,
                'preface': preface,
                'sections': sections,
                'epilogue': epilogue,
                'overview': overview,
                'char_count': sum(len(item.get('text', '')) for item in overview),
                **base,
            }
        return {'title': final.get('title', '创作回顾'), 'overview': final.get('findings', []), **base}

    @staticmethod
    def work_entries(works, jobs, summaries=None):
        if summaries is None:
            summaries = {work_id: object_or(job['result']) for work_id, job in jobs.items() if job['state'] == 'complete'}
        entries = []
        for row in works:
            job = jobs.get(row['id'])
            summary = summaries.get(row['id'], {})
            entries.append({**visible_work(row), 'summary': summary.get('summary'), 'topics': summary.get('topics', []),
                            'fetch_state': row['fetch_state'], 'fetched_at': row['fetched_at'],
                            'analysis_state': job['state'] if job else 'idle',
                            'error': row['error'] or (job['error'] if job else None)})
        return sorted(entries, key=lambda row: (-row['created_at'], row['id']))

    def finish_analysis(self, db, run, analysis, state, error=None):
        db.execute('UPDATE analyses SET state=?,error=? WHERE id=?', (state,error,analysis['id']))
        result = self.build_report(db, run, {**dict(analysis), 'state': state})
        db.execute('INSERT OR REPLACE INTO reports(analysis_id,payload) VALUES(?,?)',
                   (analysis['id'], dump(result)))

    def restart_page(self, db, run_id, page):
        generation = page['generation'] + 1
        db.execute("UPDATE pages SET state='listing',offset='0',generation=?,first_page=NULL,upstream_total=NULL,visited='[\"0\"]',error=NULL WHERE run_id=? AND kind=?",
                   (generation, run_id, page['kind']))
        db.execute("DELETE FROM issues WHERE run_id=? AND stage='list' AND item LIKE ?", (run_id, page['kind'] + '/%'))
        enqueue(db, run_id, 'list', f"{page['kind']}/{generation}/0", {'kind': page['kind'], 'offset': '0', 'generation': generation})

    def source_for(self, run, remember):
        if run['mode'] == 'demo':
            return DemoSource(run['end'])
        secret = self.vault.get('zhihu/' + run['connection_id'], bool(remember))
        return self.source_factory(secret) if secret else None

    def obtain_quota(self, run, source, stage):
        key = run['connection_id']
        group = 'creator' if stage == 'fetch' else 'user_data'
        now = time.time()
        record = self.quotas.get(key)
        if record and record['expiry'] > now:
            if record.get('error'):
                return record['error'], False
            remain = record['remaining'].get(group)
            if remain is None:
                return SourceError('blocked', '知乎没有返回此接口的可用免费额度。'), False
            return (group, True) if remain > 0 else (group, False)
        matching_calls = any(item['lane'] == key and item['stage'] in SYNC for item in self.futures.values())
        if key not in self.quota_pending and not matching_calls and len(self.quota_pending) < 2:
            self.quota_pending[key] = self.sync_pool.submit(source.quota)
        return None, False

    def refresh_quotas(self):
        while True:
            try:
                key = self.quota_refreshes.get_nowait()
            except Empty:
                break
            self.quotas.pop(key, None)
            previous = self.quota_pending.pop(key, None)
            if previous:
                previous.cancel()

    def finish_quota(self):
        for key, future in list(self.quota_pending.items()):
            if not future.done():
                continue
            self.quota_pending.pop(key)
            now = time.time()
            try:
                remaining = future.result()
                positive = [value for value in remaining.values() if value > 0]
                ttl = 20 if positive and min(positive) <= 3 else 90
                self.quotas[key] = {'remaining': remaining, 'expiry': min(now + ttl, next_day())}
            except SourceError as error:
                self.quotas[key] = {'error': error, 'expiry': now + max(15, error.retry_after or 0)}
            except Exception:
                self.quotas[key] = {'error': SourceError('transient', '暂时无法核对知乎额度。'), 'expiry': now + 30}

    def loop(self):
        while not self.stop.is_set():
            try:
                self.finish_quota()
                self.finish_jobs()
                with self.store.tx(write=True) as db:
                    self.refresh_quotas()
                    self.advance_sync(db)
                    self.advance_analyses(db)
                    self.dispatch(db)
            except Exception as error:
                print(f'后台协调器遇到错误 ({type(error).__name__})。', flush=True)
            self.wake.wait(0.18 if self.futures or self.quota_pending else 0.6)
            self.wake.clear()

    def advance_sync(self, db):
        now = time.time()
        db.execute("UPDATE runs SET state='queued',error=NULL,next_at=NULL WHERE state='waiting_quota' AND next_at<=?", (now,))
        for run in db.execute("SELECT * FROM runs WHERE state IN ('queued','running')").fetchall():
            pages = db.execute('SELECT state FROM pages WHERE run_id=?', (run['id'],)).fetchall()
            if any(row['state'] in ('listing','verifying') for row in pages):
                continue
            works = self.works(db, run['id'])
            if any(row['fetch_state'] in ACTIVE for row in works):
                continue
            problems = db.execute("SELECT 1 FROM issues WHERE run_id=? AND stage='list' LIMIT 1", (run['id'],)).fetchone()
            partial = problems or any(row['state'] != 'complete' for row in pages) or any(row['fetch_state'] != 'complete' for row in works)
            db.execute('UPDATE runs SET state=?,error=NULL,next_at=NULL WHERE id=?', ('partial' if partial else 'complete', run['id']))

    def advance_analyses(self, db):
        for analysis in db.execute("SELECT * FROM analyses WHERE state IN ('queued','running','waiting_input')").fetchall():
            run = self.must_run(db, analysis['run_id'])
            if run['state'] == 'cancelled':
                db.execute("UPDATE analyses SET state='cancelled' WHERE id=?", (analysis['id'],))
                continue
            missing = db.execute('''SELECT w.* FROM works AS w WHERE w.run_id=? AND w.included=1 AND w.fetch_state='complete'
                                   AND NOT EXISTS(SELECT 1 FROM jobs AS j WHERE j.run_id=w.run_id AND j.stage='work' AND j.target=? || w.id)''',
                                 (run['id'], analysis['id'] + '/')).fetchall()
            for work in missing:
                self.initialize_work(db, run, analysis, work)
            if db.execute("SELECT 1 FROM jobs WHERE analysis_id=? AND stage IN ('work','chunk') AND state IN ('queued','running') LIMIT 1", (analysis['id'],)).fetchone():
                if analysis['state'] == 'waiting_input':
                    db.execute("UPDATE analyses SET state='queued' WHERE id=?", (analysis['id'],))
                continue
            if run['state'] not in DONE:
                db.execute("UPDATE analyses SET state='waiting_input' WHERE id=?", (analysis['id'],))
                continue
            works = self.works(db, run['id'])
            rows = self.summary_rows(db, analysis['id'])
            summaries = {work['id']: object_or(rows[work['id']]['result']) for work in works
                         if work['id'] in rows and rows[work['id']]['state'] == 'complete'}
            if not summaries:
                db.execute("DELETE FROM jobs WHERE analysis_id=? AND stage IN ('group','plan','section','overall')", (analysis['id'],))
                state = 'complete' if not works and run['state'] == 'complete' else 'partial'
                self.finish_analysis(db, run, analysis, state)
                continue
            prompt_version = analysis_prompt_version(analysis)
            preferred_fw = analysis['framework_id'] if 'framework_id' in analysis.keys() else AUTO_FRAMEWORK
            summary_versions = sorted((key, digest(value)) for key, value in summaries.items())
            if prompt_version == LEGACY_PROMPT_VERSION:
                version = digest(summary_versions)
            elif prompt_version == ANNUAL_LONGFORM_PROMPT_VERSION:
                works_metadata = [(work['id'], work['kind'], info['created_at'], info['title'])
                                  for work in works for info in [object_or(work['data'])]]
                version = digest([summary_versions, works_metadata, run['state'], preferred_fw])
            else:
                works_metadata = [(work['id'], work['kind'], info['created_at'], info['title'])
                                  for work in works for info in [object_or(work['data'])]]
                version = digest([summary_versions, works_metadata, run['state']])
            if analysis['aggregate_version'] != version:
                db.execute("DELETE FROM jobs WHERE analysis_id=? AND stage IN ('group','plan','section','overall')", (analysis['id'],))
                self.enqueue_groups(db, run, analysis, works, summaries, version, prompt_version)
                db.execute("UPDATE analyses SET state='queued',aggregate_version=? WHERE id=?", (version, analysis['id']))
                continue
            if db.execute("SELECT 1 FROM jobs WHERE analysis_id=? AND stage='group' AND state IN ('queued','running') LIMIT 1", (analysis['id'],)).fetchone():
                continue
            group_failed = db.execute("SELECT 1 FROM jobs WHERE analysis_id=? AND stage='group' AND state='failed' LIMIT 1", (analysis['id'],)).fetchone()
            if prompt_version == ANNUAL_LONGFORM_PROMPT_VERSION:
                self.advance_annual_longform(db, run, analysis, works, summaries, version, preferred_fw, group_failed)
                continue
            overall = db.execute("SELECT * FROM jobs WHERE analysis_id=? AND stage='overall'", (analysis['id'],)).fetchone()
            if overall is not None and overall['state'] in ACTIVE:
                continue
            full_coverage = run['state'] == 'complete' and len(summaries) == len(works) and not group_failed
            if overall is None:
                groups = self.merged_groups(db, analysis['id'])
                payload = {}
                if prompt_version in (LEGACY_PROMPT_VERSION, TIMELINE_PROMPT_VERSION):
                    stats = self.report_stats(db, run, summaries)
                    payload['stats'] = {**stats, 'topics': stats['topics'][:18]}
                if prompt_version == TIMELINE_PROMPT_VERSION:
                    payload['coverage'] = {'analyzed': len(summaries), 'discovered': len(works),
                                           'complete': full_coverage}
                self.enqueue_overall(db, run, analysis, works, groups, payload, version, prompt_version)
                continue
            partial = not full_coverage or overall['state'] != 'complete'
            message = overall['error'] or ('部分分组分析失败，可恢复分析。' if group_failed else None)
            self.finish_analysis(db, run, analysis, 'partial' if partial else 'complete', message)

    def advance_annual_longform(self, db, run, analysis, works, summaries, version, preferred_fw, group_failed):
        aid = analysis['id']
        works_meta = [{**object_or(row['data']), 'published_on': published_on(object_or(row['data'])['created_at'])}
                      for row in works]
        groups = self.merged_groups(db, aid)
        stats = self.report_stats(db, run, summaries)

        plan_job = db.execute("SELECT * FROM jobs WHERE analysis_id=? AND stage='plan'", (aid,)).fetchone()
        if plan_job is None:
            estimator = partial(estimate_request, prompt_version=ANNUAL_LONGFORM_PROMPT_VERSION)
            plan_payload = build_plan_input(works_meta, summaries, groups, stats, preferred_framework=preferred_fw,
                                            estimator=estimator)
            enqueue(db, run['id'], 'plan', f'{aid}/{version}', plan_payload, aid)
            return
        if plan_job['state'] in ACTIVE:
            return
        if plan_job['state'] != 'complete':
            self.finish_analysis(db, run, analysis, 'partial', plan_job['error'] or '年终总结大纲规划失败，可恢复分析。')
            return

        plan_result = object_or(plan_job['result'])
        framework = get_framework(plan_result['framework_id'])
        section_jobs = db.execute("SELECT * FROM jobs WHERE analysis_id=? AND stage='section' ORDER BY target", (aid,)).fetchall()
        if not section_jobs:
            estimator = partial(estimate_request, prompt_version=ANNUAL_LONGFORM_PROMPT_VERSION)
            for index, spec in enumerate(plan_result['sections']):
                sec_payload = build_section_input(framework, plan_result, index, works_meta, summaries, groups,
                                                  estimator=estimator)
                enqueue(db, run['id'], 'section', f"{aid}/{version}/{index:02d}-{spec['id']}", sec_payload, aid)
            return
        if any(row['state'] in ACTIVE for row in section_jobs):
            return

        completed_sections = [object_or(row['result']) for row in section_jobs if row['state'] == 'complete']
        section_failed = any(row['state'] == 'failed' for row in section_jobs)
        if not completed_sections:
            first_error = next((row['error'] for row in section_jobs if row['error']), None)
            self.finish_analysis(db, run, analysis, 'partial', first_error or '年终总结章节撰写失败，可恢复分析。')
            return

        overall = db.execute("SELECT * FROM jobs WHERE analysis_id=? AND stage='overall'", (aid,)).fetchone()
        if overall is None:
            estimator = partial(estimate_request, prompt_version=ANNUAL_LONGFORM_PROMPT_VERSION)
            overall_payload = build_overall_input(framework, plan_result, completed_sections, works_meta, stats,
                                                  estimator=estimator)
            enqueue(db, run['id'], 'overall', f'{aid}/{version}', overall_payload, aid)
            return
        if overall['state'] in ACTIVE:
            return

        full_coverage = (run['state'] == 'complete' and len(summaries) == len(works)
                         and not group_failed and not section_failed)
        partial_run = not full_coverage or overall['state'] != 'complete'
        message = (overall['error']
                   or ('部分章节撰写失败，可恢复分析补全。' if section_failed else None)
                   or ('部分分组分析失败，可恢复分析。' if group_failed else None))
        self.finish_analysis(db, run, analysis, 'partial' if partial_run else 'complete', message)

    def analysis_config(self, db, analysis):
        if not analysis['config_id']:
            return DEMO_CONFIG, None
        row = db.execute('SELECT * FROM configs WHERE id=?', (analysis['config_id'],)).fetchone()
        return validate_config(object_or(row['data'])), row['credential']

    def initialize_work(self, db, run, analysis, work):
        aid, work_id = analysis['id'], work['id']
        current = summary_job(db, aid, work_id)
        if current:
            return
        info = object_or(work['data'])
        prompt_version = analysis_prompt_version(analysis)
        common = {'work_id': work_id, 'title': info['title'], 'kind': info['kind']}
        if prompt_version != LEGACY_PROMPT_VERSION:
            common['published_on'] = published_on(info['created_at'])
        cache_key = digest([work['hash'], common])
        compatible_version = analysis['version']
        if prompt_version == ARTICLE_PROMPT_VERSION:
            compatible_version = digest([analysis['config_id'] or 'demo', INSIGHT_PROMPT_VERSION, SCHEMA_VERSION])
        cached = db.execute('''SELECT jobs.result FROM jobs JOIN analyses AS owner ON owner.id=jobs.analysis_id
                              JOIN runs AS source ON source.id=owner.run_id
                              WHERE jobs.stage='work' AND jobs.state='complete' AND owner.version IN (?,?) AND source.connection_id IS ?
                                AND json_extract(jobs.input,'$.cache_key')=? LIMIT 1''',
                            (analysis['version'], compatible_version, run['connection_id'], cache_key)).fetchone()
        if cached and run['mode'] == 'real':
            enqueue(db, run['id'], 'work', f'{aid}/{work_id}', {'cache_key': cache_key}, aid, cached['result'])
            return
        parts = chunk_paragraphs(object_or(work['paragraphs'], []), 4500, prompt_version=prompt_version)
        if not parts:
            enqueue(db, run['id'], 'work', f'{aid}/{work_id}', {'cache_key': cache_key}, aid)
            db.execute("UPDATE jobs SET state='failed',error='正文没有可分析文本。' WHERE analysis_id=? AND stage='work' AND target=?", (aid, f'{aid}/{work_id}'))
            return
        if len(parts) == 1:
            payload = common | {'paragraphs': parts[0]}
            enqueue(db, run['id'], 'work', f'{aid}/{work_id}', {'payload': payload, 'cache_key': cache_key}, aid)
            return
        for index, part in enumerate(parts):
            enqueue(db, run['id'], 'chunk', f'{aid}/{work_id}/{index:08d}', {'payload': common | {'paragraphs': part}}, aid)
        enqueue(db, run['id'], 'work', f'{aid}/{work_id}', {'payload': common, 'parts': len(parts), 'cache_key': cache_key}, aid)

    def enqueue_groups(self, db, run, analysis, works, summaries, version, prompt_version):
        grouped = defaultdict(list)
        labels = {}
        stats = self.report_stats(db, run, summaries)
        top = {self.topic_key(item['label']): item['label'] for item in stats['topics'][:12]}
        analyzed = [object_or(row['data']) for row in works if row['id'] in summaries]
        chronological = prompt_version != LEGACY_PROMPT_VERSION
        if chronological:
            analyzed.sort(key=lambda info: (info['created_at'], info['id']))
        for info in analyzed:
            work_id = info['id']
            summary = summaries[work_id]
            date = published_on(info['created_at'])
            item = {'work_id': work_id, 'title': info['title'], 'summary': summary['summary'],
                    'topics': summary['topics'], 'findings': summary['findings']}
            if chronological:
                item['published_on'] = date
            if prompt_version == ANNUAL_LONGFORM_PROMPT_VERSION:
                if summary.get('angle'):
                    item['angle'] = summary['angle']
                if summary.get('reader_value'):
                    item['reader_value'] = summary['reader_value']
            grouped[('month', date[:7])].append(item)
            known = {self.topic_key(topic) for topic in summary['topics']} & top.keys()
            for topic in sorted(known):
                grouped[('topic', topic)].append(item)
                labels[topic] = top[topic]
            if not known:
                grouped[('topic', '其他主题')].append(item)
        reusable = {}
        if prompt_version == ARTICLE_PROMPT_VERSION and run['mode'] == 'real':
            prior = digest([analysis['config_id'], INSIGHT_PROMPT_VERSION, SCHEMA_VERSION])
            reusable = dict(db.execute('''SELECT j.input,j.result FROM jobs AS j JOIN analyses AS a ON a.id=j.analysis_id
                                          WHERE j.run_id=? AND a.version=? AND j.stage='group' AND j.state='complete'
                                          ORDER BY j.id''', (run['id'], prior)))
        elif prompt_version == ANNUAL_LONGFORM_PROMPT_VERSION and run['mode'] == 'real':
            reusable = dict(db.execute('''SELECT j.input,j.result FROM jobs AS j JOIN analyses AS a ON a.id=j.analysis_id
                                          WHERE j.run_id=? AND a.version=? AND j.stage='group' AND j.state='complete'
                                          ORDER BY j.id''', (run['id'], analysis['version'])))
        aid = analysis['id']
        for (kind, key), items in sorted(grouped.items()):
            label = labels.get(key, key)
            base = {'kind': kind, 'label': label}
            max_input = 4500
            batch, batches = [], []
            for item in items:
                candidate = batch + [item]
                if batch and estimate_request(base | {'items': candidate}, 'group', prompt_version=prompt_version) > max_input:
                    batches.append(batch)
                    batch = [item]
                else:
                    batch = candidate
            batches.append(batch)
            for index, batch in enumerate(batches):
                inputs = base | {'items': batch}
                copied = reusable.get(dump(inputs))
                if copied is None and prompt_version == ANNUAL_LONGFORM_PROMPT_VERSION and len(batch) == 1:
                    copied = dump({'findings': batch[0]['findings'][:3]})
                enqueue(db, run['id'], 'group', f'{aid}/{version}/{digest([kind,key,index])}', inputs, aid,
                        copy_result=copied)

    @staticmethod
    def article_evidence(groups, dates):
        payload = {'groups': [], 'work_dates': {}}
        included = {}
        seen = set()
        cross_period = []
        for index, group in enumerate(groups):
            if group['kind'] != 'topic':
                continue
            for finding_index, finding in enumerate(group['findings']):
                months = {dates[ref['work_id']][:7] for ref in finding['refs'] if ref['work_id'] in dates}
                if len(months) > 1:
                    cross_period.append((-len(months), index, finding_index))
        anchors = {}
        for _, index, finding_index in sorted(cross_period):
            anchors.setdefault(index, finding_index)
        candidates = list(anchors.items())[:3]
        candidates.extend((index, offset) for offset in range(3) for index, group in enumerate(groups)
                          if len(group['findings']) > offset)
        for index, offset in candidates:
            if (index, offset) in seen:
                continue
            seen.add((index, offset))
            source = groups[index]
            finding = source['findings'][offset]
            group = included.get(index)
            if group is None:
                group = {'kind': source['kind'], 'label': source['label'], 'findings': []}
                payload['groups'].append(group)
            new_dates = {ref['work_id']: dates[ref['work_id']] for ref in finding['refs']
                         if ref['work_id'] in dates and ref['work_id'] not in payload['work_dates']}
            group['findings'].append(finding)
            payload['work_dates'].update(new_dates)
            if estimate_request(payload, 'overall', prompt_version=ARTICLE_PROMPT_VERSION) <= 2800:
                included[index] = group
                continue
            group['findings'].pop()
            for work_id in new_dates:
                del payload['work_dates'][work_id]
            if not group['findings']:
                payload['groups'].pop()
        return payload

    def enqueue_overall(self, db, run, analysis, works, groups, payload, version, prompt_version):
        job_target = f"{analysis['id']}/{version}"
        legacy = prompt_version == LEGACY_PROMPT_VERSION
        dates = {} if legacy else {row['id']: published_on(object_or(row['data'])['created_at']) for row in works}
        if prompt_version == ARTICLE_PROMPT_VERSION:
            enqueue(db, run['id'], 'overall', job_target, self.article_evidence(groups, dates), analysis['id'])
            return
        limit = 6200
        slim = [{'kind': group['kind'], 'label': group['label'], 'findings': []} for group in groups]
        payload['groups'] = slim
        if not legacy:
            payload['work_dates'] = {}
        # Sample each group before returning to large groups for later findings.
        for index in range(4):
            for source, target in zip(groups, slim):
                findings = source['findings']
                if len(findings) <= index:
                    continue
                if legacy:
                    finding = {'text': findings[index]['text'][:600], 'refs': findings[index]['refs'][:3]}
                    added_dates = {}
                else:
                    spread = list(dict.fromkeys((0, len(findings) - 1, len(findings) // 2, 1)))
                    if len(spread) <= index:
                        continue
                    finding = findings[spread[index]]
                    added_dates = {ref['work_id']: dates[ref['work_id']] for ref in finding['refs']
                                   if ref['work_id'] in dates and ref['work_id'] not in payload['work_dates']}
                    payload['work_dates'].update(added_dates)
                target['findings'].append(finding)
                if estimate_request(payload, 'overall', prompt_version=prompt_version) > limit:
                    target['findings'].pop()
                    for work_id in added_dates:
                        del payload['work_dates'][work_id]
        enqueue(db, run['id'], 'overall', job_target, payload, analysis['id'])

    def dispatch(self, db):
        sync_counts = Counter(item['lane'] for item in self.futures.values() if item['stage'] in SYNC)
        model_counts = Counter(item['lane'] for item in self.futures.values() if item['stage'] in MODEL)
        skipped_runs = defaultdict(list)
        submitted_runs = set()
        backgrounds = db.execute('''SELECT j.*,r.mode,r.connection_id,r.start,r.end,c.remember
                                     FROM jobs AS j JOIN runs AS r ON r.id=j.run_id
                                     LEFT JOIN connections AS c ON c.id=r.connection_id
                                     LEFT JOIN analyses AS a ON a.id=j.analysis_id
                                     WHERE j.state='queued' AND j.available_at<=? AND
                                      ((j.analysis_id IS NULL AND r.state IN ('queued','running')) OR
                                       (j.analysis_id IS NOT NULL AND a.state IN ('queued','running')))
                                     ORDER BY CASE WHEN j.stage='chunk' THEN 0 ELSE 1 END,j.id''', (time.time(),)).fetchall()
        for job in backgrounds:
            stage, run_id, analysis_id = job['stage'], job['run_id'], job['analysis_id']
            if run_id in submitted_runs and stage in SYNC and sum(sync_counts.values()) >= 4:
                continue
            if stage in SYNC:
                current = self.must_run(db, run_id)
                if current['state'] not in ACTIVE:
                    continue
                lane = job['connection_id'] or 'demo-sync'
                if sync_counts[lane] >= 2 or sum(sync_counts.values()) + len(self.quota_pending) >= 4:
                    submitted_runs.add(run_id)
                    continue
                source = self.source_for(job, job['remember'])
                if source is None:
                    self.suspend_sync(db, run_id, 'waiting_credential', '请重新提供这次导入使用的知乎凭证。')
                    continue
                if job['mode'] != 'demo':
                    group, ready = self.obtain_quota(current, source, stage)
                    if isinstance(group, SourceError):
                        if group.kind == 'auth':
                            self.suspend_sync(db, run_id, 'waiting_credential', group.message)
                        elif group.kind == 'blocked':
                            skipped_runs[run_id].append(('failed', group.message))
                        elif group.kind == 'quota':
                            skipped_runs[run_id].append(('waiting_quota', group.message))
                        else:
                            skipped_runs[run_id].append(('rate', group.message))
                        continue
                    if not ready:
                        if group is None:
                            submitted_runs.add(run_id)
                        else:
                            skipped_runs[run_id].append(('waiting_quota', f'知乎「{ "创作能力" if group == "creator" else "用户数据" }」免费额度已用完。'))
                        continue
                    self.quotas[lane]['remaining'][group] -= 1
                inputs = object_or(job['input'])
                self.submit(db, job, self.sync_pool, lane, 0, self.execute_sync, source, stage, inputs)
                sync_counts[lane] += 1
                submitted_runs.add(run_id)
                db.execute("UPDATE runs SET state='running' WHERE id=?", (run_id,))
                continue

            analysis = self.must_analysis(db, run_id, analysis_id)
            if analysis['state'] not in ACTIVE:
                continue
            config, credential = self.analysis_config(db, analysis)
            lane = config['base_url'] if credential else 'demo-model'
            if model_counts[lane] >= config['concurrency'] or sum(model_counts.values()) >= 12:
                continue
            if credential == ZHIDA_CREDENTIAL:
                raw = self.connection_secret(db, job['connection_id'])
            else:
                raw = self.vault.get(credential) if credential else None
            if credential and is_remote(config) and not raw:
                hint = '请重新连接此任务的知乎账号。' if credential == ZHIDA_CREDENTIAL else '请设置有效的模型 API Key。'
                self.suspend_analysis(db, run_id, analysis_id, 'waiting_model', hint)
                continue
            prompt_version = analysis_prompt_version(analysis)
            payload, infer_stage = self.model_payload(db, job, prompt_version)
            if payload is None:
                continue
            cost = estimate_request(payload, infer_stage, prompt_version=prompt_version) if credential else 0
            agent = self.agent_factory(config, raw or '', demo=not bool(credential))
            infer = agent.infer if prompt_version == PROMPT_VERSION else partial(agent.infer, prompt_version=prompt_version)
            self.submit(db, job, self.agent_pool, lane, cost, infer, infer_stage, payload)
            model_counts[lane] += 1
            db.execute("UPDATE analyses SET state='running' WHERE id=?", (analysis_id,))
        for run_id, reasons in skipped_runs.items():
            if run_id in submitted_runs or any(item['run_id'] == run_id and item['stage'] in SYNC for item in self.futures.values()):
                continue
            states = {state for state, _ in reasons}
            state, reason = next(((state, reason) for state,reason in reasons if state == 'failed'), reasons[0])
            next_at = next_day() + 3 if state == 'waiting_quota' else None
            if state != 'failed' and 'rate' in states:
                state = 'waiting_quota'
                reason = '暂时无法核对知乎额度，将自动重试。'
                next_at = self.quotas.get(self.must_run(db, run_id)['connection_id'], {}).get('expiry', time.time() + 30)
            if state == 'failed':
                db.execute("INSERT OR REPLACE INTO issues VALUES(?, 'quota', 'availability', ?)", (run_id, reason))
            self.suspend_sync(db, run_id, state, reason, next_at)

    def model_payload(self, db, job, prompt_version):
        info = object_or(job['input'])
        if job['stage'] not in ('work','chunk'):
            return info, job['stage']
        if not info.get('parts'):
            return info.get('payload'), info.get('infer_stage', job['stage'])
        prefix = job['target'] + '/'
        selector = info.get('selector', prefix)
        children = db.execute("SELECT * FROM jobs WHERE analysis_id=? AND stage='chunk' AND substr(target,1,?)=? AND instr(substr(target,?),'/')=0 ORDER BY target",
                              (job['analysis_id'], len(selector), selector, len(selector) + 1)).fetchall()
        if len(children) != info['parts'] or any(child['state'] in ACTIVE for child in children):
            return None, 'work'
        if any(child['state'] == 'failed' for child in children):
            db.execute("UPDATE jobs SET state='failed',error='部分正文分块分析失败，可重试此作品。' WHERE id=?", (job['id'],))
            return None, 'work'
        results = [object_or(child['result']) for child in children]
        payload = info['payload'] | {'chunks': results}
        limit = 6000
        if len(results) <= 2 or estimate_request(payload, 'work', prompt_version=prompt_version) <= limit:
            return payload, 'work'
        batches, batch = [], []
        for result in results:
            candidate = info['payload'] | {'chunks': batch + [result]}
            if len(batch) >= 2 and estimate_request(candidate, 'work', prompt_version=prompt_version) > limit:
                batches.append(batch)
                batch = [result]
            else:
                batch = candidate
        batches.append(batch)
        level = info.get('level', 0) + 1
        selector = prefix + 'reduce-' + str(level) + '/'
        for index, batch in enumerate(batches):
            enqueue(db, job['run_id'], 'chunk', selector + f'{index:08d}',
                    {'payload': info['payload'] | {'chunks': batch}, 'infer_stage': 'work'}, job['analysis_id'])
        info.update(parts=len(batches), selector=selector, level=level)
        db.execute('UPDATE jobs SET input=? WHERE id=?', (dump(info), job['id']))
        return None, 'work'

    def suspend_sync(self, db, run_id, state, message, next_at=None):
        self.reset_claims(db, run_id, None, SYNC)
        db.execute('UPDATE runs SET state=?,error=?,next_at=? WHERE id=?', (state, message, next_at, run_id))

    def suspend_analysis(self, db, run_id, analysis_id, state, message, excluded_job=None):
        self.reset_claims(db, run_id, analysis_id, MODEL, excluded_job)
        db.execute('UPDATE analyses SET state=?,error=? WHERE id=?', (state, message, analysis_id))

    def submit(self, db, job, pool, lane, cost, function, *args):
        claim = uid()
        db.execute("UPDATE jobs SET state='running',attempts=attempts+1,claim=?,cost=? WHERE id=?", (claim, cost, job['id']))
        future = pool.submit(function, *args)
        self.futures[future] = {'id': job['id'], 'stage':job['stage'], 'claim': claim, 'lane': lane, 'run_id':job['run_id']}
        future.add_done_callback(lambda _: self.wake.set())

    def execute_sync(self, source, stage, inputs):
        if stage in ('list', 'verify'):
            return source.listing(inputs['kind'], inputs['offset'])
        result = source.detail(inputs['url'], inputs['kind'], inputs['token'])
        return {'paragraphs': normalize_html(result['body']), 'title': result['title']}

    def finish_jobs(self):
        for future, active in list(self.futures.items()):
            if not future.done():
                continue
            with self.store.tx(write=True) as db:
                job = db.execute("SELECT * FROM jobs WHERE id=? AND claim=? AND state='running'", (active['id'], active['claim'])).fetchone()
                if job:
                    self.commit_job(db, job, future)
            self.futures.pop(future)

    def commit_job(self, db, job, future):
        db.execute('SAVEPOINT work_result')
        try:
            result = future.result()
            if job['stage'] in MODEL:
                output, tokens = result
                db.execute('UPDATE analyses SET used_tokens=used_tokens+? WHERE id=?', (tokens, job['analysis_id']))
                db.execute("UPDATE jobs SET result=? WHERE id=?", (dump(output), job['id']))
            elif job['stage'] in ('list','verify'):
                self.finish_list(db, job, result)
            else:
                self.finish_fetch(db, job, result)
            db.execute("UPDATE jobs SET state='complete',claim=NULL,cost=0,error=NULL WHERE id=?", (job['id'],))
        except Exception as error:
            db.execute('ROLLBACK TO work_result')
            if not isinstance(error, (SourceError, AgentError)):
                print(f'后台任务遇到错误 ({type(error).__name__})。', flush=True)
                error_class = SourceError if job['stage'] in SYNC else AgentError
                error = error_class('invalid', '后台任务未能处理这项数据。')
            self.finish_error(db, job, error)
        finally:
            db.execute('RELEASE work_result')

    def finish_error(self, db, job, error):
        run_id, aid, stage = job['run_id'], job['analysis_id'], job['stage']
        run = self.must_run(db, run_id)
        if stage in SYNC and run['connection_id'] and error.kind == 'quota':
            group = 'creator' if stage == 'fetch' else 'user_data'
            quota = self.quotas.get(run['connection_id'])
            if quota and 'remaining' in quota:
                quota['remaining'][group] = 0
            db.execute("UPDATE jobs SET state='queued',claim=NULL,cost=0,attempts=0 WHERE id=?", (job['id'],))
            return
        if stage in SYNC and run['connection_id'] and error.kind in ('auth','rate','transient','unavailable','invalid'):
            self.quotas.pop(run['connection_id'], None)
        if error.kind in ('rate','transient') and job['attempts'] < 4:
            delay = max(0.45 * 2 ** job['attempts'], error.retry_after or 0)
            if delay <= 180:
                if isinstance(error, AgentError) and error.kind == 'transient':
                    db.execute('UPDATE analyses SET used_tokens=used_tokens+? WHERE id=?', (job['cost'], aid))
                db.execute("UPDATE jobs SET state='queued',claim=NULL,cost=0,available_at=?,error=NULL WHERE id=?", (time.time()+delay, job['id']))
                return
        if isinstance(error, AgentError) and error.kind == 'invalid' and stage in ('plan', 'section', 'overall') and job['attempts'] < 2:
            db.execute('UPDATE analyses SET used_tokens=used_tokens+? WHERE id=?', (job['cost'], aid))
            db.execute("UPDATE jobs SET state='queued',claim=NULL,cost=0,available_at=?,error=NULL WHERE id=?", (time.time()+0.6, job['id']))
            return
        if stage in SYNC and error.kind in ('auth','quota','blocked'):
            states = {'auth': 'waiting_credential','quota':'waiting_quota','blocked':'failed'}
            self.suspend_sync(db, run_id, states[error.kind], error.message, next_day()+3 if error.kind == 'quota' else None)
            if error.kind == 'quota':
                db.execute("UPDATE jobs SET attempts=0 WHERE id=?", (job['id'],))
            return
        if stage in MODEL:
            if error.kind in ('auth','model','provider_quota'):
                self.suspend_analysis(db, run_id, aid, 'waiting_provider_quota' if error.kind == 'provider_quota' else 'waiting_model', error.message, job['id'])
                return
            if error.kind in ('transient','invalid'):
                db.execute('UPDATE analyses SET used_tokens=used_tokens+? WHERE id=?', (job['cost'], aid))
        db.execute("UPDATE jobs SET state='failed',claim=NULL,cost=0,error=? WHERE id=?", (error.message, job['id']))
        if stage == 'fetch':
            status = 'unavailable' if error.kind == 'unavailable' else 'failed'
            db.execute('UPDATE works SET fetch_state=?,error=? WHERE run_id=? AND id=?', (status,error.message,run_id,job['target']))
        if stage in ('list','verify'):
            kind = object_or(job['input'])['kind']
            db.execute("UPDATE pages SET state='failed',error=? WHERE run_id=? AND kind=?", (error.message,run_id,kind))

    def finish_list(self, db, job, response):
        run_id = job['run_id']
        run = self.must_run(db, run_id)
        info = object_or(job['input'])
        kind, generation = info['kind'], info['generation']
        page = db.execute('SELECT * FROM pages WHERE run_id=? AND kind=?', (run_id, kind)).fetchone()
        if page['generation'] != generation:
            return
        signature = digest([response['end'], response['next_offset'],
                            [[item.get('ContentType'), item.get('Url'), item.get('CreatedAt')]
                             if isinstance(item, dict) else None for item in response['items']]])
        total = response['total']
        if job['stage'] == 'verify':
            if signature != page['first_page'] or total != page['upstream_total']:
                if generation < 2:
                    self.restart_page(db, run_id, page)
                else:
                    db.execute("UPDATE pages SET state='failed',error='知乎列表在扫描中持续变化，无法确认覆盖范围。' WHERE run_id=? AND kind=?", (run_id,kind))
                return
            db.execute("UPDATE pages SET state='complete',error=NULL WHERE run_id=? AND kind=?", (run_id,kind))
            db.execute('UPDATE works SET included=(seen=?) WHERE run_id=? AND kind=?', (generation,run_id,kind))
            return
        if info['offset'] == '0':
            db.execute('UPDATE pages SET first_page=?,upstream_total=? WHERE run_id=? AND kind=?', (signature,total,run_id,kind))
        for index, raw in enumerate(response['items']):
            try:
                item = normalize_item(raw, kind)
            except SourceError:
                identifier = f"{kind}/{generation}/{info['offset']}/{index}"
                db.execute("INSERT OR IGNORE INTO issues VALUES(?, 'list', ?, '有作品缺少有效的时间、类型或原文链接，无法纳入报告。')", (run_id,identifier))
                continue
            if not run['start'] <= item['created_at'] < run['end']:
                continue
            existing = db.execute('SELECT fetch_state,data FROM works WHERE run_id=? AND id=?', (run_id,item['id'])).fetchone()
            if existing and existing['fetch_state'] == 'complete':
                item['title'] = item['title'] or object_or(existing['data'])['title']
            db.execute('''INSERT INTO works(run_id,id,kind,data,seen,included,fetch_state) VALUES(?,?,?,?,?,?,'queued')
                          ON CONFLICT(run_id,id) DO UPDATE SET data=excluded.data,seen=excluded.seen''',
                       (run_id,item['id'],kind,dump(item),generation,int(generation==0)))
            enqueue(db, run_id, 'fetch', item['id'], {key: item[key] for key in ('url','kind','token')})
        if response['end']:
            db.execute("UPDATE pages SET state='verifying' WHERE run_id=? AND kind=?", (run_id,kind))
            enqueue(db, run_id, 'verify', f'{kind}/{generation}', {'kind':kind,'offset':'0','generation':generation})
            return
        cursor = response['next_offset']
        visited = object_or(page['visited'], [])
        if cursor is None or cursor in visited or cursor_moves_back(info['offset'], cursor):
            db.execute("UPDATE pages SET state='failed',error='知乎返回了缺失、重复或回退的分页位置。' WHERE run_id=? AND kind=?", (run_id,kind))
            return
        visited.append(cursor)
        db.execute('UPDATE pages SET offset=?,visited=? WHERE run_id=? AND kind=?', (cursor,dump(visited),run_id,kind))
        enqueue(db, run_id, 'list', f'{kind}/{generation}/{cursor}', {'kind':kind,'offset':cursor,'generation':generation})

    def finish_fetch(self, db, job, result):
        run_id, work_id = job['run_id'], job['target']
        row = db.execute('SELECT data FROM works WHERE run_id=? AND id=?', (run_id,work_id)).fetchone()
        if row is None:
            return
        info = object_or(row['data'])
        if not info['title'] and result['title']:
            info['title'] = result['title']
        paragraphs = result['paragraphs']
        error = None if paragraphs else '正文没有可分析文本。'
        db.execute('UPDATE works SET data=?,paragraphs=?,hash=?,fetch_state=?,error=?,fetched_at=? WHERE run_id=? AND id=?',
                   (dump(info), dump(paragraphs), digest(paragraphs), 'complete' if paragraphs else 'unavailable',
                    error, int(time.time()), run_id, work_id))
