"""The board's offline HTTPS stand-ins (fixtures/standins.json): one TLS listener, routes chosen by the Host header."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import ssl
from urllib.parse import urlsplit

MAX_BODY = 1 << 20


def load(config):
    doc = json.loads(Path(config).read_text())
    return doc, {host.lower(): spec.get('routes') or {} for host, spec in doc['hosts'].items()}


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def reply(self):
        if self.command not in ('GET', 'HEAD'):   # read the body, or it would be parsed as the next keep-alive request
            length = int(self.headers.get('Content-Length') or 0)
            if length < 0 or length > MAX_BODY:
                self.send_error(413)
                return
            self.rfile.read(length)
        host = (self.headers.get('Host') or '').rsplit(':', 1)[0].strip('[]').lower()
        path = urlsplit(self.path).path
        lookup = 'GET' if self.command == 'HEAD' else self.command
        route = self.server.routes.get(host, {}).get('%s %s' % (lookup, path))
        status = int(route.get('status', 200)) if route else 404
        body = route.get('json') if route else {'error': 'NotFound', 'message': 'no board stand-in for this path'}
        payload = json.dumps(body).encode()
        print(json.dumps({'host': host, 'method': self.command, 'path': path, 'status': status}), flush=True)
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(payload)

    do_GET = do_HEAD = do_POST = reply

    def log_message(self, *args):
        pass


def serve(config, work, port=None):
    doc, routes = load(config)
    server = ThreadingHTTPServer(('127.0.0.1', int(doc['port'] if port is None else port)), Handler)
    server.daemon_threads = True
    server.routes = routes
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(Path(work) / 'server.pem', Path(work) / 'server.key')
    server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


def main():
    p = argparse.ArgumentParser()
    p.add_argument('config', type=Path)
    p.add_argument('work', type=Path)
    p.add_argument('--port', type=int)
    a = p.parse_args()
    serve(a.config, a.work, a.port).serve_forever()


if __name__ == '__main__':
    main()
