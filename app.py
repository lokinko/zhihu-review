#!/usr/bin/env python3
"""Serve the local HTML application and its same-origin API."""

import argparse
from html import escape
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
from pathlib import Path
import secrets
import signal
from socketserver import TCPServer
import sys
import threading
from urllib.parse import parse_qs, unquote, urlsplit

from analysis_agent import AgentError
from frameworks import list_frameworks
from pipeline import Engine
from storage import AppError, dump
from zhihu_source import SourceError, parse_content_url


WEB = Path(__file__).resolve().parent / 'web'
ASSETS = {'/': ('index.html', 'text/html; charset=utf-8'),
          '/styles.css': ('styles.css', 'text/css; charset=utf-8'),
          '/app.js': ('app.js', 'text/javascript; charset=utf-8')}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
BODY_LIMIT = 128 * 1024


def default_data():
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / 'zhihu-works'
    return Path.home() / '.local' / 'share' / 'zhihu-works'


def report_document(report):
    works = {work['id']: work for work in report['works']}
    numbers = {}

    def render_paragraph(item):
        references = []
        cited = dict.fromkeys(ref['work_id'] for ref in item.get('refs', []))
        for work_id in cited:
            if work_id in works:
                number = numbers.setdefault(work_id, len(numbers) + 1)
                references.append(f'<sup><a href="#work-{number}" aria-label="出处 {number}">[{number}]</a></sup>')
        return f'<p>{escape(item["text"])}{"".join(references)}</p>'

    sections = report.get('sections') or []
    preface = report.get('preface') or []
    epilogue = report.get('epilogue') or []
    if not report.get('overview'):
        prose = '<p class="empty">这次还没有生成回顾正文。</p>'
    elif sections or preface or epilogue:
        blocks = []
        if preface:
            blocks.append(f'<section class="preface">{"".join(render_paragraph(item) for item in preface)}</section>')
        for section in sections:
            kicker = f'<span class="chapter-kicker">{escape(section["kicker"])}</span>' if section.get('kicker') else ''
            heading = f'<h2>{escape(section["heading"])}</h2>' if section.get('heading') else ''
            lead = f'<em class="chapter-lead">{escape(section["lead"])}</em>' if section.get('lead') else ''
            body = ''.join(render_paragraph(item) for item in section.get('paragraphs', []))
            highlight = (f'<blockquote class="chapter-highlight">{escape(section["highlight"])}</blockquote>'
                         if section.get('highlight') else '')
            blocks.append(f'<section class="chapter">{kicker}{heading}{lead}{body}{highlight}</section>')
        if epilogue:
            blocks.append(
                f'<section class="epilogue"><span class="chapter-kicker">终章 · 写给明年</span>'
                f'{"".join(render_paragraph(item) for item in epilogue)}</section>'
            )
        prose = ''.join(blocks) or '<p class="empty">这次还没有生成回顾正文。</p>'
    else:
        paragraphs = [render_paragraph(item) for item in report['overview']]
        prose = ''.join(paragraphs) or '<p class="empty">这次还没有生成回顾正文。</p>'

    demo = report['mode'] == 'demo'
    sources = []
    for work_id, number in numbers.items():
        work = works[work_id]
        title = escape(work['title'] or '未命名作品')
        if demo:
            title += ' <span class="sample">（样例作品）</span>'
        elif report['mode'] == 'real':
            url, kind = work['url'], work['kind']
            try:
                token = parse_content_url(url, kind)
            except SourceError:
                pass
            else:
                if work_id == f'{kind}:{token}':
                    title = f'<a href="{escape(url)}" rel="noreferrer">{title}</a>'
        sources.append(f'<li id="work-{number}">{title}</li>')

    appendix = ''
    if sources:
        appendix = (f'<footer class="sources" aria-labelledby="sources-heading">'
                    f'<h2 id="sources-heading">原文出处</h2><ol>{"".join(sources)}</ol></footer>')
    framework = report.get('framework') or {}
    eyebrow_parts = []
    if framework.get('name'):
        eyebrow_parts.append(f'<span class="fw-badge">年度框架 · {escape(framework["name"])}</span>')
    if demo:
        eyebrow_parts.append('<small class="sample">样例数据</small>')
    eyebrow = f'<div class="eyebrow-row">{"".join(eyebrow_parts)}</div>' if eyebrow_parts else ''
    subtitle = f'<div class="subtitle">{escape(report["subtitle"])}</div>' if report.get('subtitle') else ''
    keywords = report.get('keywords') or []
    kw_html = (f'<div class="keywords">{"".join(f"<span>#{escape(kw)}</span>" for kw in keywords)}</div>'
               if keywords else '')
    trend_html = (f'<aside class="trend-note"><strong>年度内容趋势</strong>'
                  f'<span>{escape(report["trend_summary"])}</span></aside>'
                  if report.get('trend_summary') else '')
    title = escape(report['title'])
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{title}</title><style>
body {{ margin: 0; background: #f8f3e9; color: #352e27; font: 17px/1.95 "Songti SC", "Noto Serif CJK SC", Georgia, serif; }}
main {{ max-width: 46rem; margin: auto; padding: clamp(28px, 7vw, 84px) clamp(20px, 5vw, 52px); }}
header {{ padding-bottom: 1.5rem; border-bottom: 1px solid #e2d6c5; }}
.eyebrow-row {{ display: flex; flex-wrap: wrap; align-items: center; gap: .6rem; margin-bottom: .8rem; font-family: system-ui, sans-serif; }}
.fw-badge {{ display: inline-block; padding: .2rem .65rem; border-radius: 999px; background: #efe4d2; color: #6c4c33; font-size: .78rem; font-weight: 600; }}
h1 {{ margin: 0; font: 700 clamp(28px, 5vw, 44px)/1.25 "Songti SC", "Noto Serif CJK SC", Georgia, serif; color: #2b231c; }}
.subtitle {{ margin-top: .7rem; color: #6a5b4c; font: 400 1.02rem/1.6 system-ui, sans-serif; }}
.keywords {{ display: flex; flex-wrap: wrap; gap: .45rem; margin-top: 1rem; font-family: system-ui, sans-serif; }}
.keywords span {{ padding: .18rem .55rem; border-radius: 6px; background: #f2eadc; color: #6c533e; font-size: .8rem; }}
.trend-note {{ margin-top: 1.5rem; padding: 1rem 1.2rem; border-left: 3px solid #c79a6b; background: #fdfaf3; border-radius: 0 8px 8px 0; font: 400 .95rem/1.75 system-ui, sans-serif; color: #544639; }}
.trend-note strong {{ display: block; margin-bottom: .25rem; color: #7b5333; font-size: .82rem; letter-spacing: .04em; }}
.prose {{ margin-top: 2rem; overflow-wrap: anywhere; }}
.prose p {{ margin: 0 0 1.3em; white-space: pre-wrap; }}
.chapter {{ margin-top: 2.6rem; padding-top: 2rem; border-top: 1px solid #e7dccb; }}
.chapter-kicker {{ display: block; margin-bottom: .35rem; color: #8c6340; font: 600 .8rem/1.4 system-ui, sans-serif; letter-spacing: .08em; }}
.chapter h2 {{ margin: 0 0 .5rem; font: 700 1.45rem/1.35 "Songti SC", "Noto Serif CJK SC", Georgia, serif; color: #2d241d; }}
.chapter-lead {{ display: block; margin-bottom: 1.15rem; color: #6d5d4e; font: 400 .94rem/1.65 system-ui, sans-serif; font-style: normal; }}
.chapter-highlight {{ margin: 1.35rem 0 0; padding: .85rem 1.1rem; background: #f4ece0; border-radius: 8px; color: #5c422c; font: 500 .96rem/1.7 "Songti SC", Georgia, serif; }}
.epilogue {{ margin-top: 2.8rem; padding: 1.5rem 1.6rem; background: #fcf7ee; border: 1px solid #e7d8c2; border-radius: 12px; }}
.epilogue p:last-child {{ margin-bottom: 0; }}
a {{ color: #735138; text-underline-offset: .18em; }}
sup {{ margin-inline-start: .22em; font-size: .72em; line-height: 0; font-family: system-ui, sans-serif; }}
sup a {{ text-decoration: none; }}
sup a:hover, sup a:focus-visible {{ text-decoration: underline; }}
.sources {{ margin-top: 3rem; padding-top: 1.2rem; border-top: 1px solid #dfd3c3; font: .85em/1.7 system-ui, sans-serif; }}
.sources h2 {{ margin: 0; font-size: 1em; }}
.sources ol {{ margin: .55em 0 0; padding-inline-start: 1.7em; }}
.sample, .sources, .empty {{ color: #6e6255; }}
</style></head><body><main><article>
<header>{eyebrow}<h1>{title}</h1>{subtitle}{kw_html}</header>
{trend_html}
<div class="prose">{prose}</div>
{appendix}
</article></main></body></html>'''


class Server(ThreadingHTTPServer):
    def __init__(self, port, engine):
        super().__init__(('127.0.0.1', port), Handler)
        self.engine = engine
        self.session = secrets.token_urlsafe(32)
        self.csrf = secrets.token_urlsafe(32)
        port = self.server_address[1]
        self.hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}
        self.origins = {'http://' + host for host in self.hosts}

    def server_bind(self):
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


class Handler(BaseHTTPRequestHandler):
    server_version = 'ZhihuWorks/1.0'
    sys_version = ''

    def setup(self):
        self.request.settimeout(35)
        super().setup()

    def log_message(self, format, *args):
        # Requests may carry identifiers or credentials. Diagnostics stay at the operation level.
        pass

    def do_GET(self):
        self.handle_request('GET')

    def do_POST(self):
        self.handle_request('POST')

    def do_PUT(self):
        self.handle_request('PUT')

    def do_DELETE(self):
        self.handle_request('DELETE')

    def respond(self, payload, status=200, mime='application/json; charset=utf-8', headers=None):
        if not isinstance(payload, bytes):
            payload = dump(payload).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        chosen = headers or {}
        self.send_header('Content-Security-Policy', chosen.get('Content-Security-Policy', CSP))
        for name, value in chosen.items():
            if name.lower() != 'content-security-policy':
                self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def body(self):
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError as error:
            raise AppError('请求长度无效。') from error
        if not 0 <= length <= BODY_LIMIT:
            raise AppError('请求体超出大小限制。', 413)
        if not length:
            return {}
        if self.headers.get_content_type() != 'application/json':
            raise AppError('请使用 JSON 请求。', 415)
        try:
            result = json.loads(self.rfile.read(length))
        except (ValueError, TimeoutError) as error:
            raise AppError('请求体不是有效的 JSON。') from error
        if not isinstance(result, dict):
            raise AppError('请求体应为 JSON 对象。')
        return result

    def authorize(self, method):
        try:
            token = SimpleCookie(self.headers.get('Cookie', '')).get('zhihu_works_session')
        except CookieError:
            token = None
        if not token or not hmac.compare_digest(token.value.encode(), self.server.session.encode()):
            raise AppError('本地会话已失效，请刷新此页面。', 403)
        origin = self.headers.get('Origin')
        fetch_site = self.headers.get('Sec-Fetch-Site', 'none')
        if (origin and origin not in self.server.origins) or fetch_site not in ('same-origin','none'):
            raise AppError('这个请求来源未获允许。', 403)
        if method != 'GET' and not hmac.compare_digest(self.headers.get('X-CSRF-Token', '').encode(), self.server.csrf.encode()):
            raise AppError('请求会话已失效，请刷新此页面。', 403)

    def handle_request(self, method):
        try:
            if self.headers.get('Host', '').lower() not in self.server.hosts:
                raise AppError('请通过本机地址访问。', 403)
            parsed = urlsplit(self.path)
            if method == 'GET' and parsed.path == '/health':
                self.respond({'status': 'ok'})
                return
            if method == 'GET' and parsed.path in ASSETS:
                filename, mime = ASSETS[parsed.path]
                headers = {'Set-Cookie': f'zhihu_works_session={self.server.session}; Path=/; HttpOnly; SameSite=Strict'} if parsed.path == '/' else None
                self.respond((WEB / filename).read_bytes(), mime=mime, headers=headers)
                return
            if not parsed.path.startswith('/api/'):
                raise AppError('未找到此页面。', 404)
            self.authorize(method)
            parts = [unquote(part) for part in parsed.path.strip('/').split('/')][1:]
            if any('/' in part or '\x00' in part for part in parts):
                raise AppError('路径无效。', 404)
            data = self.body() if method in ('POST','PUT','DELETE') else {}
            response, status = self.route(method, parts, parse_qs(parsed.query), data)
            if isinstance(response, bytes):
                self.respond(response, status, 'text/html; charset=utf-8', {'Content-Disposition': 'attachment; filename="zhihu-works-report.html"',
                     'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"})
            else:
                self.respond(response, status)
        except AppError as error:
            self.respond({'error': str(error)}, error.status)
        except AgentError as error:
            self.respond({'error': error.message}, {'auth': 401, 'rate': 429, 'transient': 502}.get(error.kind, 400))
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception as error:
            print(f'应用请求遇到错误 ({type(error).__name__})。', flush=True)
            self.respond({'error': '应用暂时无法处理此请求。'}, 500)

    def route(self, method, parts, query, data):
        engine = self.server.engine
        if parts == ['bootstrap'] and method == 'GET':
            return {'csrf': self.server.csrf, 'connection': engine.get_connection(),
                    'config': engine.config(), 'runs': engine.runs(), 'frameworks': list_frameworks()}, 200
        if parts == ['frameworks'] and method == 'GET':
            return {'frameworks': list_frameworks()}, 200
        if parts == ['connections'] and method == 'POST':
            return {'connection': engine.connect(data)}, 200
        if parts[0] == 'connections' and len(parts) >= 2:
            if len(parts) == 2 and method == 'DELETE':
                engine.disconnect(parts[1])
                return {'ok': True}, 200
            if len(parts) == 3 and parts[2] == 'reauthorize' and method == 'POST':
                return {'connection': engine.connect(data, parts[1])}, 200
        if parts == ['inference-config']:
            if method == 'GET':
                return {'config': engine.config()}, 200
            if method == 'PUT':
                return {'config': engine.save_model(data)}, 200
            if method == 'DELETE':
                engine.clear_model()
                return {'ok': True}, 200
        if parts == ['inference-config','test'] and method == 'POST':
            engine.test_model(data)
            return {'ok': True}, 200
        if parts == ['runs']:
            if method == 'GET':
                return {'runs': engine.runs()}, 200
            if method == 'POST':
                request_key = self.headers.get('Idempotency-Key')
                if request_key and len(request_key) > 100:
                    raise AppError('请求标识过长。')
                return {'run': engine.new_run(data, request_key)}, 201
        if parts[0] == 'runs' and len(parts) >= 2:
            run_id = parts[1]
            tail = parts[2:]
            analysis = query.get('analysis_id', [None])[0]
            if not tail and method == 'GET':
                return engine.run_details(run_id, include_works=query.get('include_works') == ['1']), 200
            if not tail and method == 'DELETE':
                engine.delete_run(run_id)
                return {'ok': True}, 200
            if tail in (['resume'], ['cancel'], ['pause']) and method == 'POST':
                engine.action(run_id, tail[0])
                return {'ok': True}, 200
            if tail == ['report'] and method == 'GET':
                return {'report': engine.report(run_id, analysis)}, 200
            if tail == ['report.html'] and method == 'GET':
                report = engine.report(run_id, analysis)
                if report is None:
                    raise AppError('还没有可以导出的报告。', 409)
                return report_document(report).encode('utf-8'), 200
            if len(tail) == 2 and tail[0] == 'works' and method == 'GET':
                return {'work': engine.work_details(run_id, tail[1], analysis)}, 200
            if tail == ['analyses'] and method == 'POST':
                return {'analysis_id': engine.new_analysis(run_id, data)}, 201
            if len(tail) == 2 and tail[0] == 'analyses' and method == 'GET':
                return {'analysis': engine.analysis_details(run_id, tail[1])}, 200
            if len(tail) == 3 and tail[0] == 'analyses' and tail[2] in ('resume', 'cancel', 'pause') and method == 'POST':
                engine.action(run_id, tail[2], tail[1], data.get('work_id'))
                return {'ok': True}, 200
        raise AppError('未找到此接口。', HTTPStatus.NOT_FOUND)


def main():
    parser = argparse.ArgumentParser(description='知乎创作回顾本地 HTML 应用')
    parser.add_argument('--port', type=int, default=8765, help='本机端口，0 自动选择')
    parser.add_argument('--data-dir', type=Path, default=default_data(), help='本地应用数据目录')
    args = parser.parse_args()
    engine = Engine(args.data_dir)
    try:
        with Server(args.port, engine) as server:
            def stop(*_):
                threading.Thread(target=server.shutdown, daemon=True).start()
            signal.signal(signal.SIGTERM, stop)
            print(f'知乎创作回顾 http://127.0.0.1:{server.server_address[1]}/', flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    finally:
        engine.close()


if __name__ == '__main__':
    main()
