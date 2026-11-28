import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from socketserver import TCPServer
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from urllib.parse import urlsplit

from analysis_agent import (ANNUAL_LONGFORM_PROMPT_VERSION, ARTICLE_PROMPT_VERSION, INSIGHT_PROMPT_VERSION,
                            LEGACY_PROMPT_VERSION, SCHEMA_VERSION, TIMELINE_PROMPT_VERSION, estimate_request)
from app import Server
from pipeline import BEIJING, Engine, cursor_moves_back, digest, published_on, window
from storage import Vault
from zhihu_source import DemoSource, SourceError, ZhihuSource, normalize_item
from datetime import datetime


TEST_SOURCE_KEY = 'fixture-zhihu-access-secret'
TEST_MODEL_KEY = 'fixture-model-api-key'


class MemoryKeychain:
    def __init__(self):
        self.items = {}

    def get(self, account):
        return self.items.get(account)

    def set(self, account, value):
        self.items[account] = value

    def delete(self, account):
        self.items.pop(account, None)


class SourceFixture:
    def __init__(self):
        self.demo = DemoSource(int(time.time()))
        self.quota_calls = 0
        self.detail_calls = []
        self.exhausted = False
        self.quota_scenario = False
        self.empty_body = False
        self.long_body = False
        self.opaque_cursor = False

    def validate(self):
        pass

    def factory(self, supplied):
        if supplied != TEST_SOURCE_KEY:
            raise SourceError('auth', '知乎凭证无效。')
        return self

    def quota(self):
        self.quota_calls += 1
        return {'user_data': 800, 'creator': 800}

    def listing(self, kind, offset, limit=50):
        if self.opaque_cursor:
            data = self.demo.listing(kind, '0', 2)
            if offset == '0':
                return {**data, 'end': False, 'next_offset': '²'}
            return self.demo.listing(kind, '2', 50)
        if self.quota_scenario and kind == 'article' and not self.exhausted:
            if not self.detail_calls:
                time.sleep(0.2)
            self.exhausted = True
            raise SourceError('quota', '列表免费额度用完。')
        return self.demo.listing(kind, offset, min(limit, 4))

    def detail(self, url, kind, token):
        self.detail_calls.append((kind, token))
        result = self.demo.detail(url, kind, token)
        if self.empty_body and kind == 'article':
            return {**result, 'body': '<script>hidden()</script>'}
        if self.long_body and len(self.detail_calls) == 1:
            return {**result, 'body': '<p>看见街道</p>' * 1300}
        return result


def fixture_result(data):
    work_id = data.get('work_id')
    if work_id:
        if data.get('paragraphs'):
            first = data['paragraphs'][0]
            refs = [{'work_id': work_id, 'paragraph': first['id']}]
        else:
            refs = data['chunks'][0]['findings'][0]['refs']
        return {'summary': '作品摘要', 'topics': ['城市观察', '写作练习'],
                'angle': '生活观察', 'reader_value': '把具体观察整理成可供参考的温暖线索。',
                'findings': [{'text': '逐篇观点', 'refs': refs}]}
    if 'items' in data:
        return {'findings': [{'text': '分组观点', 'refs': data['items'][0]['findings'][0]['refs']}]}
    if 'framework_catalog' in data:
        chosen = data['framework_catalog'][0]
        work_ids = [item['work_id'] for item in data.get('work_profiles', [])]
        group_labels = [item['label'] for item in data.get('group_briefs', [])]
        sections = []
        for idx, ch in enumerate(chosen['chapters']):
            sections.append({
                'id': ch['id'],
                'kicker': ch['kicker'],
                'heading': ch['default_heading'],
                'focus': ch['role'],
                'work_ids': work_ids[idx::len(chosen['chapters'])] or work_ids[:2],
                'group_labels': group_labels[:2],
                'key_points': ['结合真实作品细节展开温暖回顾'],
            })
        return {
            'framework_id': chosen['id'],
            'framework_reason': '这一年的内容扎实温暖，与该框架高度契合。',
            'trend_summary': '从细微观察走向可共享的方法沉淀。',
            'keywords': ['认真观察', '温和分享', '长期记录'],
            'tone_notes': '以具体行动细节表达真诚肯定。',
            'sections': sections,
        }
    if 'chapter' in data:
        chapter = data['chapter']
        refs = []
        for work in data.get('works', []):
            for finding in work.get('findings', []):
                refs.extend(finding.get('refs', []))
        if not refs:
            for group in data.get('groups', []):
                for finding in group.get('findings', []):
                    refs.extend(finding.get('refs', []))
        chosen_refs = refs[:2]
        return {
            'id': chapter['id'],
            'kicker': chapter['kicker'],
            'heading': chapter['heading'],
            'lead': '这一章记录了你认真落笔的温暖片段。',
            'paragraphs': [
                {'text': f"在「{chapter['heading']}」这段旅程里，你用扎实的细节为读者留出了清晰的参照。", 'refs': chosen_refs[:1]},
                {'text': '回头重读这些文字，能看见你把个人探索慢慢沉淀成善意分享的过程。', 'refs': chosen_refs[-1:]},
            ],
            'highlight': '认真记录生活与思考本身，就是一份温柔的力量。',
        }
    if 'sections_written' in data:
        refs = [ref for sec in data['sections_written'] for ref in sec.get('refs', [])]
        return {
            'title': '可回溯的温暖年终总结',
            'subtitle': '致认真记录过去一年的你',
            'preface': [{'text': '翻开这一年的回答与文章，一条温暖而清晰的创作线索慢慢浮现。', 'refs': refs[:1]}],
            'epilogue': [{'text': '新的一年，愿你继续带着这份踏实与善意，写下打动自己的文字。', 'refs': refs[-1:]}],
        }
    refs = next((finding['refs'] for group in data['groups'] for finding in group['findings']), [])
    return {'title': '可回溯的年度报告', 'findings': [{'text': '整体观点', 'refs': refs}]} if refs else {'title': '空报告', 'findings': []}


class FixtureServer(ThreadingHTTPServer):
    def server_bind(self):
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


class ModelFixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        server = self.server
        data = json.loads(body['messages'][1]['content'])
        authorization = self.headers['Authorization']
        with server.lock:
            server.calls.append((self.path, authorization, body))
            server.active += 1
            server.peak = max(server.peak, server.active)
            invalid = server.invalid and data.get('work_id') not in (None, 'test')
            if invalid:
                server.invalid = False
        try:
            time.sleep(0.035)
            result = fixture_result(data)
            if invalid:
                result['findings'][0]['refs'][0]['paragraph'] = 'this-paragraph-does-not-exist'
            if server.quota_denied:
                status, response = 429, {'error': {'code': 'insufficient_quota'}}
            elif server.denied and authorization != 'Bearer ' + TEST_MODEL_KEY + '-updated':
                status, response = 401, {'error': {'message': 'fixture access rejected'}}
            else:
                status, response = 200, {'choices': [{'message': {'content': json.dumps(result)}}], 'usage': {'total_tokens': 71}}
        finally:
            with server.lock:
                server.active -= 1
        encoded = json.dumps(response).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class Api:
    def __init__(self, server):
        self.server = server
        self.cookie = ''
        self.csrf = ''

    def call(self, method, path, payload=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=15)
        options = {'Cookie': self.cookie, 'X-CSRF-Token': self.csrf, 'Content-Type': 'application/json'}
        conn.request(method, path, json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None,
                     headers=options | (headers or {}))
        result = conn.getresponse()
        content = result.read()
        cookie = result.getheader('Set-Cookie')
        if cookie:
            self.cookie = cookie.split(';', 1)[0]
        ctype = result.getheader('Content-Type')
        conn.close()
        return result.status, json.loads(content) if ctype.startswith('application/json') else content

    def json(self, method, path, data=None, *, headers=None, status=200):
        code, value = self.call(method, path, data, headers)
        if code != status:
            raise AssertionError((method, path, code, value))
        return value

    def authorize(self):
        code, _ = self.call('GET', '/')
        assert code == 200, code
        self.csrf = self.json('GET', '/api/bootstrap')['csrf']


class UpstreamContractTests(unittest.TestCase):
    def test_official_read_requests_and_response_identity(self):
        from io import BytesIO
        from urllib.parse import parse_qs
        captured = []
        item = {'ContentType':'answer', 'Url':'https://www.zhihu.com/answer/921990123456789123',
                'CreatedAt':1794000000, 'Title':'接口测试', 'Summary':'摘要'}
        token = item['Url'].rsplit('/', 1)[1]

        def response(request, timeout):
            parsed = urlsplit(request.full_url)
            query = parse_qs(parsed.query)
            captured.append((parsed.path, query, request.header_items()))
            payloads = {
                '/api/v1/quota': [{'APIID':'creator', 'RemainingQuota':10}, {'APIID':'user_data', 'RemainingQuota':2}],
                '/api/v1/user/contents': {'Items':[item], 'Paging':{'IsEnd':False, 'NextOffset':'cursor-a', 'Totals':13}},
                '/api/v1/user/content_detail': {'ContentType':'answer','ContentToken':token,'Url':item['Url'],'Body':'<p>正文</p>'},
            }
            return BytesIO(json.dumps({'Code':0,'Data':payloads[parsed.path]}).encode())

        source = ZhihuSource(TEST_SOURCE_KEY, opener=response)
        self.assertEqual({'creator':10,'user_data':2},source.quota())
        page = source.listing('answer','cursor-z')
        self.assertEqual('cursor-a',page['next_offset'])
        self.assertEqual(token,normalize_item(page['items'][0],'answer')['token'])
        self.assertEqual('<p>正文</p>',source.detail(item['Url'],'answer',token)['body'])
        self.assertEqual({'ContentType':['answer'],'SortField':['ts'],'SortOrder':['desc'],'Limit':['50'],'Offset':['cursor-z']},captured[1][1])
        for _,_,headers in captured:
            clean = {key.lower(): value for key,value in headers}
            self.assertEqual('Bearer '+TEST_SOURCE_KEY, clean['authorization'])
            self.assertTrue(clean['x-request-timestamp'].isdigit())


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.keys = MemoryKeychain()
        self.source = SourceFixture()
        self.model = FixtureServer(('127.0.0.1', 0), ModelFixture)
        self.model.lock = threading.Lock()
        self.model.calls = []
        self.model.active = self.model.peak = 0
        self.model.invalid = False
        self.model.denied = False
        self.model.quota_denied = False
        self.serve(self.model)
        self.start_app()
        self.addCleanup(self.close_app)

    def serve(self, server):
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        if server is self.model:
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        return worker

    def start_app(self):
        self.engine = Engine(self.temp.name, vault=Vault(self.keys), source_factory=self.source.factory)
        self.app = Server(0, self.engine)
        self.serve(self.app)
        self.api = Api(self.app)
        self.api.authorize()

    def close_app(self):
        self.app.shutdown()
        self.app.server_close()
        self.engine.close()

    def config(self, **kwargs):
        return {'base_url': f'http://127.0.0.1:{self.model.server_port}/v1', 'model': 'fixture-model',
                'api_key': TEST_MODEL_KEY, 'concurrency': 2, **kwargs}

    def wait(self, run_id, predicate, timeout=24):
        stop = time.monotonic() + timeout
        while time.monotonic() < stop:
            detail = self.api.json('GET', '/api/runs/' + run_id)
            if predicate(detail['run']):
                return detail
            time.sleep(0.08)
        self.fail(f'Pipeline did not reach expected state: {detail}')

    def current(self, run_id, sync, analysis):
        return self.wait(run_id, lambda run: run['state'] == sync and run['analysis_state'] == analysis)

    def real(self, configured=True):
        self.api.json('POST', '/api/connections', {'secret': TEST_SOURCE_KEY, 'remember': True})
        if configured:
            self.api.json('PUT', '/api/inference-config', self.config())
        return self.api.json('POST', '/api/runs', {'mode': 'real', 'range': 'rolling_year'}, status=201)['run']['id']

    def test_demo_html_export_and_http_boundaries(self):
        from html import escape
        import re

        from app import report_document

        unauthorized = Api(self.app)
        self.assertEqual(403, unauthorized.call('GET', '/api/bootstrap')[0])
        self.assertEqual(403, self.api.call('POST','/api/runs', {'mode':'demo'}, {'Origin':'https://example.org'})[0])
        self.assertEqual(403, self.api.call('GET','/health', headers={'Host':'elsewhere.example'})[0])
        post = {'mode': 'demo', 'range': 'year_to_date'}
        first = self.api.json('POST','/api/runs', post,headers={'Idempotency-Key':'one'},status=201)['run']
        second = self.api.json('POST','/api/runs', post,headers={'Idempotency-Key':'one'},status=201)['run']
        self.assertEqual(first['id'], second['id'])
        self.assertEqual(409, self.api.call('POST','/api/runs', post | {'range':'rolling_year'}, {'Idempotency-Key':'one'})[0])
        path = '/api/runs/' + first['id']
        result = self.current(first['id'], 'complete', 'complete')
        self.assertGreater(result['run']['analyzed'], 0)
        self.assertEqual([], self.model.calls)
        report = self.api.json('GET', path + '/report')['report']
        html = self.api.json('GET', path + '/report.html').decode()
        self.assertTrue(report['coverage']['complete'])
        self.assertEqual(1, html.count('<article>'))
        self.assertIn(f'<h1>{escape(report["title"])}</h1>', html)
        self.assertIn('样例数据', html)
        self.assertIn('样例作品', html)
        self.assertIn('原文出处', html)
        self.assertNotIn('href="https://', html)
        prose = html.split('<div class="prose">', 1)[1].split('</div>', 1)[0]
        self.assertEqual([escape(item['text']) for item in report['overview']],
                         [paragraph.split('<sup>', 1)[0] for paragraph in re.findall(r'<p>(.*?)</p>', prose, re.S)])
        for unwanted in ('<table', '创作统计', '覆盖完整', '发现 ', '全文 ', '已分析 ', '有缺失 ', '推理模型',
                         '主题与月份分析', '作品清单', '北京时间'):
            self.assertNotIn(unwanted, html)
        self.assertIn('年度框架', html)
        self.assertIn('<section class="chapter">', html)
        self.assertIn('终章 · 写给明年', html)
        self.assertGreater(report.get('char_count', 0), 1200)
        ref = report['overview'][0]['refs'][0]
        work = self.api.json('GET', f"{path}/works/{ref['work_id']}")['work']
        self.assertIn(ref['paragraph'], [p['id'] for p in work['paragraphs']])

        legacy_base = {k: v for k, v in report.items()
                       if k not in ('format', 'sections', 'preface', 'epilogue', 'framework', 'trend_summary', 'keywords', 'subtitle')}
        snapshot = {
            **legacy_base, 'title': '旧报告 <回望>', 'mode': 'real',
            'overview': [
                {'text': '第一段 <街道> & 灯光', 'refs': [
                    {'work_id': 'answer:42', 'paragraph': 'p1'},
                    {'work_id': 'answer:42', 'paragraph': 'p2'},
                    {'work_id': 'answer:99', 'paragraph': 'p1'},
                ]},
                {'text': '第二段', 'refs': [
                    {'work_id': 'article:23', 'paragraph': 'p1'},
                    {'work_id': 'answer:42', 'paragraph': 'p3'},
                ]},
            ],
            'works': [
                {'id': 'article:23', 'title': '出处暂缺', 'kind': 'article',
                 'url': 'https://zhuanlan.zhihu.com/redirect'},
                {'id': 'article:24', 'title': '未引用作品标记', 'kind': 'article',
                 'url': 'https://zhuanlan.zhihu.com/p/24'},
                {'id': 'answer:42', 'title': '散步 & 写作', 'kind': 'answer',
                 'url': 'https://www.zhihu.com/question/17/answer/42'},
            ],
        }
        with self.engine.store.tx(write=True) as db:
            db.execute('UPDATE reports SET payload=? WHERE analysis_id=?', (json.dumps(snapshot), report['analysis_id']))
        historical = self.api.json('GET', f"{path}/report.html?analysis_id={report['analysis_id']}").decode()
        self.assertIn('<h1>旧报告 &lt;回望&gt;</h1>', historical)
        paragraphs = historical.split('<div class="prose">', 1)[1].split('</div>', 1)[0]
        self.assertEqual(
            [('第一段 &lt;街道&gt; &amp; 灯光', ['1']), ('第二段', ['2', '1'])],
            [(paragraph.split('<sup>', 1)[0], re.findall(r'<sup><a href="#work-([0-9]+)"', paragraph))
             for paragraph in re.findall(r'<p>(.*?)</p>', paragraphs, re.S)],
        )
        self.assertIn('>[1]</a></sup>', paragraphs)
        self.assertIn('>[2]</a></sup>', paragraphs)
        self.assertIn('<li id="work-1"><a href="https://www.zhihu.com/question/17/answer/42" rel="noreferrer">散步 &amp; 写作</a></li>', historical)
        self.assertIn('<li id="work-2">出处暂缺</li>', historical)
        self.assertNotIn('未引用作品标记', historical)
        self.assertNotIn('id="work-3"', historical)
        empty = report_document({**snapshot, 'overview': []})
        self.assertIn('<p class="empty">这次还没有生成回顾正文。</p>', empty)
        self.assertNotIn('原文出处', empty)

        self.api.json('DELETE', path)
        self.assertEqual(404, self.api.call('GET',path)[0])

    def test_real_protocol_parallel_reanalysis_with_reference_rejection(self):
        self.source.long_body = True
        self.source.opaque_cursor = True
        self.api.json('POST','/api/inference-config/test', self.config())
        self.model.invalid = True
        run_id = self.real()
        path = '/api/runs/' + run_id
        detail = self.current(run_id, 'complete', 'partial')
        aid = detail['run']['analysis_id']
        failed = next(issue['work_id'] for issue in detail['issues'] if issue['stage'] == 'analysis')
        self.api.json('POST',f'{path}/analyses/{aid}/resume', {'work_id':failed})
        result = self.current(run_id, 'complete', 'complete')['run']
        self.assertEqual(13, result['analyzed'])
        self.assertEqual(2, self.model.peak)
        payloads = [json.loads(body['messages'][1]['content']) for _, _, body in self.model.calls]
        self.assertTrue(any('chunks' in data and 'published_on' in data for data in payloads))
        report = self.api.json('GET', path + '/report')['report']
        dates = {work['id']: published_on(work['created_at']) for work in report['works']}
        self.assertNotIn('works', self.api.json('GET', path))
        task_works = self.api.json('GET', path + '?include_works=1')['works']
        self.assertEqual(report['works'], task_works)
        group_inputs = [data for data in payloads if 'items' in data]
        self.assertEqual({'month', 'topic'}, {data['kind'] for data in group_inputs})
        for data in group_inputs:
            items = data['items']
            self.assertTrue(all(item['published_on'] == dates[item['work_id']] for item in items))
            self.assertEqual(sorted(item['published_on'] for item in items), [item['published_on'] for item in items])
            if data['kind'] == 'month':
                self.assertTrue(all(item['published_on'].startswith(data['label']) for item in items))
        plan_inputs = [data for data in payloads if 'framework_catalog' in data]
        section_inputs = [data for data in payloads if 'chapter' in data]
        overall_inputs = [data for data in payloads if 'sections_written' in data]
        self.assertEqual(2, len(plan_inputs))
        self.assertGreaterEqual(len(section_inputs), 6)
        self.assertEqual(2, len(overall_inputs))
        for data in section_inputs:
            self.assertLessEqual(estimate_request(data, 'section'), 6400)
            self.assertGreaterEqual(len(data['works']), 2)
            self.assertTrue(data['work_dates'])
        for data in overall_inputs:
            self.assertLessEqual(estimate_request(data, 'overall'), 3600)
            cited_ids = {ref['work_id'] for sec in data['sections_written'] for ref in sec['refs']}
            self.assertEqual({work_id: dates[work_id] for work_id in cited_ids}, data['work_dates'])
        self.assertEqual('annual_longform', report['format'])
        self.assertTrue(report['framework']['id'])
        self.assertGreaterEqual(len(report['sections']), 3)
        self.assertTrue(report['preface'] and report['epilogue'])
        self.assertGreaterEqual(len(report['overview']), len(report['preface']) + len(report['epilogue']) + len(report['sections']))
        self.assertTrue(all(path == '/v1/chat/completions' and header == 'Bearer ' + TEST_MODEL_KEY for path,header,_ in self.model.calls))
        self.assertNotIn(TEST_SOURCE_KEY, json.dumps(self.model.calls))
        count = len(self.source.detail_calls)
        settings = self.api.json('PUT', '/api/inference-config',self.config(model='second-model', api_key=''))['config']
        self.assertTrue(settings['has_key'])
        self.assertNotIn('api_key', settings)
        new = self.api.json('POST',path+'/analyses',{'framework_id':'deep_craft'},status=201)['analysis_id']
        self.current(run_id, 'complete', 'complete')
        self.assertEqual(count,len(self.source.detail_calls))
        self.assertEqual('fixture-model',self.api.json('GET',path+'/report?analysis_id='+aid)['report']['model'])
        new_report = self.api.json('GET',path+'/report?analysis_id='+new)['report']
        self.assertEqual('second-model', new_report['model'])
        self.assertEqual('deep_craft', new_report['framework']['id'])
        # Trigger a 3rd analysis with same model ('second-model') to verify token totals & warm cache hit stats
        cached_aid = self.api.json('POST', path + '/analyses', {'framework_id': 'growth_mentor'}, status=201)['analysis_id']
        self.current(run_id, 'complete', 'complete')
        run_info = self.api.json('GET', path)['run']
        self.assertEqual(3, run_info['analysis_count'])
        self.assertGreater(run_info['used_tokens'], 0)
        self.assertGreater(run_info['total_tokens'], run_info['used_tokens'])
        self.assertEqual(run_info['cache']['work_total'], run_info['cache']['work_hits'])
        self.assertGreater(run_info['cache']['hit_jobs'], 0)
        self.assertGreater(run_info['cache']['hit_rate'], 0.0)
        self.assertEqual(cached_aid, run_info['analysis_id'])
        self.assertNotIn(TEST_MODEL_KEY, self.engine.store.path.read_bytes().decode(errors='replace'))

    def test_resumed_legacy_analysis_keeps_its_prompt_and_new_version_reanalyzes(self):
        run_id = self.real(configured=False)
        self.current(run_id, 'complete', 'idle')
        self.api.json('PUT', '/api/inference-config', self.config())
        with self.engine.store.tx(write=True) as db:
            run = self.engine.must_run(db, run_id)
            previous = self.engine.make_analysis(db, run, False)
            config_id = self.engine.config_row(db)['id']
            version = digest([config_id, LEGACY_PROMPT_VERSION, SCHEMA_VERSION])
            db.execute("UPDATE analyses SET state='paused',version=? WHERE id=?", (version, previous))
        path = '/api/runs/' + run_id
        self.api.json('POST', f'{path}/analyses/{previous}/resume', {})
        self.current(run_id, 'complete', 'complete')
        legacy = [json.loads(body['messages'][1]['content']) for _, _, body in self.model.calls]
        self.assertTrue(any('work_id' in data for data in legacy))
        self.assertTrue(all('published_on' not in data and 'work_dates' not in data for data in legacy))
        self.assertTrue(all('创作回顾' not in body['messages'][0]['content'] for _, _, body in self.model.calls))
        with self.engine.store.tx(write=True) as db:
            run = self.engine.must_run(db, run_id)
            timeline = self.engine.make_analysis(db, run, False)
            version = digest([config_id, TIMELINE_PROMPT_VERSION, SCHEMA_VERSION])
            db.execute("UPDATE analyses SET state='paused',version=? WHERE id=?", (version, timeline))
        self.api.json('POST', f'{path}/analyses/{timeline}/resume', {})
        self.current(run_id, 'complete', 'complete')
        timeline_request = self.model.calls[-1][2]['messages']
        timeline_input = json.loads(timeline_request[1]['content'])
        self.assertEqual({'groups', 'work_dates', 'stats', 'coverage'}, set(timeline_input))
        self.assertIn('stats 供核对统计', timeline_request[0]['content'])
        sent = len(self.model.calls)
        with self.engine.store.tx(write=True) as db:
            run = self.engine.must_run(db, run_id)
            insight = self.engine.make_analysis(db, run, False)
            version = digest([config_id, INSIGHT_PROMPT_VERSION, SCHEMA_VERSION])
            db.execute("UPDATE analyses SET state='paused',version=? WHERE id=?", (version, insight))
        self.api.json('POST', f'{path}/analyses/{insight}/resume', {})
        self.current(run_id, 'complete', 'complete')
        insight_calls = [body['messages'] for _, _, body in self.model.calls[sent:]]
        self.assertEqual(13, sum('published_on' in json.loads(messages[1]['content']) for messages in insight_calls))
        self.assertIn('你在给一位创作者', insight_calls[-1][0]['content'])
        sent = len(self.model.calls)
        with self.engine.store.tx(write=True) as db:
            run = self.engine.must_run(db, run_id)
            article = self.engine.make_analysis(db, run, False)
            version = digest([config_id, ARTICLE_PROMPT_VERSION, SCHEMA_VERSION])
            db.execute("UPDATE analyses SET state='paused',version=? WHERE id=?", (version, article))
        self.api.json('POST', f'{path}/analyses/{article}/resume', {})
        self.current(run_id, 'complete', 'complete')
        article_calls = [body['messages'] for _, _, body in self.model.calls[sent:]]
        self.assertEqual(1, len(article_calls))
        self.assertEqual({'groups', 'work_dates'}, set(json.loads(article_calls[0][1]['content'])))
        self.assertIn('中文短文', article_calls[0][0]['content'])
        sent = len(self.model.calls)
        current = self.api.json('POST', path + '/analyses', {}, status=201)['analysis_id']
        self.current(run_id, 'complete', 'complete')
        self.assertNotEqual(article, current)
        v5_calls = [body['messages'] for _, _, body in self.model.calls[sent:]]
        self.assertTrue(any('framework_catalog' in json.loads(m[1]['content']) for m in v5_calls))
        self.assertTrue(any('chapter' in json.loads(m[1]['content']) for m in v5_calls))
        self.assertTrue(any('sections_written' in json.loads(m[1]['content']) for m in v5_calls))
        v5_report = self.api.json('GET', f'{path}/report?analysis_id={current}')['report']
        self.assertEqual('annual_longform', v5_report['format'])
        self.assertTrue(v5_report['sections'])
        previous_report = self.api.json('GET', f'{path}/report?analysis_id={previous}')['report']
        self.assertEqual(previous, previous_report['analysis_id'])
        self.assertTrue(previous_report['coverage']['complete'])

    def test_quota_groups_and_resume_after_restart(self):
        self.source.quota_scenario = True
        run_id = self.real(configured=False)
        view = self.current(run_id, 'waiting_quota', 'idle')['run']
        self.assertGreater(view['fetched'], 0)
        original_end = view['end']
        self.close_app()
        self.start_app()
        with self.engine.store.tx(write=True) as db:
            db.execute('UPDATE runs SET next_at=? WHERE id=?', (time.time() - 1, run_id))
        done = self.current(run_id, 'complete', 'idle')['run']
        self.assertEqual(13, done['fetched'])
        self.assertEqual(original_end, done['end'])
        self.assertEqual(13, len(set(self.source.detail_calls)))

    def test_textless_fulltext_is_partial(self):
        self.source.empty_body = True
        run_id = self.real(configured=False)
        status = self.current(run_id, 'partial', 'idle')['run']
        self.assertLess(status['fetched'], status['discovered'])
        self.assertEqual(status['discovered'] - status['fetched'], status['failed'])

    def test_legacy_budget_is_ignored_and_model_key_can_be_updated(self):
        self.model.denied = True
        self.api.json('POST','/api/connections',{'secret':TEST_SOURCE_KEY})
        config = self.api.json('PUT','/api/inference-config',self.config(total_tokens=10,max_tokens=1))['config']
        self.assertNotIn('total_tokens',config)
        self.assertNotIn('max_tokens',config)
        run = self.api.json('POST','/api/runs',{'mode':'real'},status=201)['run']
        self.current(run['id'], 'complete', 'waiting_model')
        self.api.json('PUT','/api/inference-config',self.config(api_key=TEST_MODEL_KEY+'-updated'))
        self.current(run['id'], 'complete', 'complete')
        self.assertTrue(all('max_tokens' not in body for _, _, body in self.model.calls))

    def test_provider_quota_can_resume_when_provider_is_ready(self):
        self.model.quota_denied = True
        run_id = self.real()
        view = self.current(run_id, 'complete', 'waiting_provider_quota')['run']
        self.assertIn('推理服务的额度不足', view['error'])
        self.model.quota_denied = False
        self.api.json('POST',f"/api/runs/{run_id}/analyses/{view['analysis_id']}/resume", {})
        self.current(run_id, 'complete', 'complete')

    def test_zhida_reuses_the_run_connection_and_requires_remote_consent(self):
        from unittest.mock import patch
        from analysis_agent import AnalysisAgent, ZHIDA_MODEL, ZHIDA_ORIGIN
        connection = self.api.json('POST','/api/connections',{'secret':TEST_SOURCE_KEY})['connection']
        settings = self.api.json('PUT','/api/inference-config',{'provider':'zhida', 'api_key':'unused-override'})['config']
        self.assertEqual((ZHIDA_ORIGIN, ZHIDA_MODEL), (settings['base_url'],settings['model']))
        self.assertEqual({'zhihu/' + connection['id']}, set(self.engine.vault.memory))
        self.assertEqual(409,self.api.call('POST','/api/runs',{'mode':'real'})[0])
        requests = []

        def fake_completion(agent, raw, key):
            body = json.loads(raw)
            requests.append((body, key))
            prompt = body['messages'][0]['content']
            payload = json.loads(prompt.split('资料 JSON：',1)[1])
            return {'choices':[{'message':{'content':json.dumps(fixture_result(payload))}}]}

        with patch.object(AnalysisAgent,'_complete',fake_completion):
            self.api.json('POST','/api/inference-config/test',{'provider':'zhida'})
            run = self.api.json('POST','/api/runs',{'mode':'real','remote_consent':True},status=201)['run']
            self.current(run['id'], 'complete', 'complete')
        self.assertTrue(requests)
        self.assertTrue(all(key == TEST_SOURCE_KEY and set(body) == {'model','messages','stream'} and len(body['messages']) == 1
                            for body,key in requests))
        self.api.json('DELETE','/api/inference-config')
        self.assertTrue(self.api.json('GET','/api/bootstrap')['connection']['available'])

    def test_pause_restart_and_cancel_without_accepting_late_results(self):
        self.source.quota_scenario = True
        run_id = self.real(configured=False)
        path = '/api/runs/' + run_id
        self.current(run_id, 'waiting_quota', 'idle')
        self.api.json('POST', path+'/pause', {})
        before = self.current(run_id, 'paused', 'idle')['run']
        self.close_app()
        self.start_app()
        self.assertEqual(before['fetched'], self.current(run_id, 'paused', 'idle')['run']['fetched'])
        self.api.json('POST', path+'/cancel', {})
        cancelled = self.current(run_id, 'cancelled', 'idle')['run']
        self.assertEqual(before['fetched'], cancelled['fetched'])
        self.assertEqual(409, self.api.call('POST', path+'/resume', {})[0])

    def test_window_and_cursor_edges(self):
        reference = int(datetime(2024, 2, 29, 19, 35, tzinfo=BEIJING).timestamp())
        self.assertEqual((int(datetime(2024, 1, 1, tzinfo=BEIJING).timestamp()),reference),window('year_to_date',reference))
        self.assertEqual((int(datetime(2023, 2, 28, 19, 35,tzinfo=BEIJING).timestamp()),reference),window('rolling_year',reference))
        just_after_midnight = int(datetime.fromisoformat('2026-01-31T16:05:00+00:00').timestamp())
        self.assertEqual('2026-02-01', published_on(just_after_midnight))
        self.assertTrue(cursor_moves_back('0008','08'))
        self.assertFalse(cursor_moves_back('0','²'))
        self.assertFalse(cursor_moves_back('100','1' * 4500))


if __name__ == '__main__':
    unittest.main()
