import argparse
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import ssl
from urllib.parse import parse_qs, unquote, urlsplit

HOST = 'en.wikipedia.org'
ARTICLES = {
    'Linux_kernel': (1, 'Linux kernel', 'The Linux kernel is the core of the Linux operating system.'),
    'Linus_Torvalds': (2, 'Linus Torvalds', 'Linus Benedict Torvalds created the Linux kernel.'),
}
REST = '/api/rest_v1/'
PCS_REL = ('wikipedia/wikipedia/tests/Test-iphonesimulator/Wikipedia.app/PlugIns/'
           'WikipediaUnitTests.xctest/Fixtures/MobilePCS.js')


class Handler(BaseHTTPRequestHandler):
    def answer(self, content_type, data):
        payload = data.encode() if isinstance(data, str) else json.dumps(data).encode()
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(payload)

    def do_GET(self):
        url = urlsplit(self.path)
        path = unquote(url.path)
        parts = path.split('/')
        params = parse_qs(url.query)
        print(path, sorted(params), flush=True)
        if path == '/w/api.php':
            article = ARTICLES['Linux_kernel'] if 'Torvalds' not in str(params) else ARTICLES['Linus_Torvalds']
            page_id, title, description = article
            return self.answer('application/json', {
                'batchcomplete': '',
                'query': {'pages': {str(page_id): {
                    'pageid': page_id, 'ns': 0, 'title': title, 'index': 1,
                    'terms': {'description': [description]},
                    'revisions': [{'revid': page_id}]
                }}}
            })
        slug = next((part for part in parts if part in ARTICLES), None)
        if slug and ('summary' in parts or 'mobile-html' in parts or parts[1:2] == ['wiki']):
            page_id, title, lead = ARTICLES[slug]
            article_url = f'https://{HOST}/wiki/{slug}'
            if 'summary' in parts:
                return self.answer('application/json', {
                    'type': 'standard', 'title': title, 'displaytitle': title, 'titles': {
                        'canonical': slug, 'normalized': title, 'display': title},
                    'namespace': {'id': 0, 'text': ''}, 'pageid': page_id, 'lang': 'en', 'dir': 'ltr',
                    'description': lead, 'extract': lead, 'extract_html': f'<p>{escape(lead)}</p>',
                    'revision': str(page_id), 'timestamp': '2026-01-01T00:00:00Z',
                    'content_urls': {'desktop': {'page': article_url}, 'mobile': {'page': article_url}},
                })
            link = '<p>See <a rel="mw:WikiLink" href="./Linus_Torvalds" title="Linus Torvalds">Linus Torvalds</a>.</p>' if slug == 'Linux_kernel' else ''
            sections = ''.join(
                f'<section data-mw-section-id="{n}"><h2>{heading}</h2>' + ''.join(
                    f'<p>{text}</p>' for _ in range(n + 2)
                ) + '</section>'
                for n, (heading, text) in enumerate((
                    ('History', 'The kernel began as a small project and developed into an operating system component.'),
                    ('Architecture', 'Core subsystems schedule processes, manage memory, and provide filesystem access.'),
                    ('Development', 'Maintainers review changes before incorporating them into the source tree.'),
                    ('Distribution', 'Distributions package the kernel alongside hardware drivers and system tools.'),
                ), 1)
            )
            return self.answer('text/html; charset=utf-8',
                f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
                f'<meta property="mw:pageId" content="{page_id}"><meta property="mw:pageNamespace" content="0">'
                f'<meta name="viewport" content="width=device-width,initial-scale=1">'
                f'<base href="https://{HOST}/wiki/"><title>{title}</title>'
                '<script src="https://meta.wikimedia.org/api/rest_v1/data/javascript/mobile/pcs"></script></head>'
                f'<body lang="en" dir="ltr" class="mw-body-content parsoid-body mw-parser-output content skin-minerva">'
                f'<div id="pcs" class="mw-parser-output"><script>pcs.c1.Page.onBodyStart();</script>'
                f'<header><div class="pcs-edit-section-header"><h1 data-id="0" class="pcs-edit-section-title">{title}</h1></div></header>'
                f'<section data-mw-section-id="0"><p>{escape(lead)}</p>{link}</section>'
                f'{sections}<script defer="true">pcs.c1.Page.onBodyEnd();</script></div></body></html>')
        if path.startswith(REST + 'data/css/'):
            return self.answer('text/css', 'body { font: 18px system-ui; } p { margin: 1em 0; }')
        if path.startswith(REST + 'data/javascript/'):
            return self.answer('application/javascript', self.server.pcs_script)
        if 'media-list' in parts:
            return self.answer('application/json', {'items': []})
        if 'mobile-html-offline-resources' in parts:
            return self.answer('application/json', [])
        self.send_error(404)

    do_HEAD = do_GET


def main():
    p = argparse.ArgumentParser()
    p.add_argument('work', type=Path)
    args = p.parse_args()
    server = ThreadingHTTPServer(('127.0.0.1', 15443), Handler)
    server.pcs_script = (Path(os.environ['FROSTLINE_BOARD_APP_ROOT']) / PCS_REL).read_text()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(args.work / 'server.pem', args.work / 'server.key')
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
