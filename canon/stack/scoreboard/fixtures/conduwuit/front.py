#!/usr/bin/env python3
"""TLS front for the continuwuity fixture (lab 4 L4-0138, TRIAGE #20 / canon4.20 item c).

  front.py WORK LISTEN_PORT UPSTREAM_PORT

Terminates TLS on 127.0.0.1:LISTEN_PORT with the fixture's lab certificate (WORK/server.pem, WORK/server.key) and forwards
every request to continuwuity on http://127.0.0.1:UPSTREAM_PORT, except the OAuth 2.0 server metadata
(/_matrix/client/v1/auth_metadata and its MSC2965 unstable path), which it answers 404 M_UNRECOGNIZED as a homeserver
without next-generation auth does. continuwuity 26.9.1 always advertises its own OAuth issuer, so Element X took the
authorization-code path through a web sheet (MEASURED lab 4 turn 32); without the metadata it offers the homeserver's
m.login.password flow, which the server still serves. Loopback only. FL_FRONT_LOG=1 writes each request's method, path
(no query) and status to WORK/front.log; nothing else is logged."""
import http.client, http.server, socketserver, ssl, sys

WORK, LISTEN, UP = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
HIDDEN = ('/_matrix/client/v1/auth_metadata', '/_matrix/client/unstable/org.matrix.msc2965/auth_metadata')
LOG = open(WORK + '/front.log', 'a', buffering=1) if __import__('os').environ.get('FL_FRONT_LOG') == '1' else None   # paths and codes only
HOP = {'connection', 'keep-alive', 'proxy-connection', 'transfer-encoding', 'upgrade', 'te', 'trailer'}


class Front(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *a):
        pass

    def _relay(self):
        path = self.path.split('?', 1)[0]
        if LOG:
            LOG.write('%s %s\n' % (self.command, path))
        n = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(n) if n else None
        if path in HIDDEN:
            data = b'{"errcode":"M_UNRECOGNIZED","error":"Unrecognized request"}'
            self.send_response(404)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        c = http.client.HTTPConnection('127.0.0.1', UP, timeout=120)
        try:
            hdr = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
            c.request(self.command, self.path, body=body, headers=hdr)
            r = c.getresponse()
            data = r.read()
            if LOG:
                LOG.write('  -> %d %s\n' % (r.status, path))
            self.send_response(r.status, r.reason)
            for k, v in r.getheaders():
                if k.lower() not in HOP and k.lower() != 'content-length':
                    self.send_header(k, v)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)
        except OSError:
            try:
                self.send_error(502)
            except OSError:
                pass
        finally:
            c.close()

    do_GET = do_POST = do_PUT = do_DELETE = do_OPTIONS = do_HEAD = do_PATCH = _relay


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def finish_request(self, request, client_address):
        # the TLS handshake runs in this connection's own thread: on the listening socket it ran inside accept(), and one
        # client that opened a connection and never spoke (a spare connection a client races and drops) held every later
        # connection behind it (MEASURED turn 39: Element X's requests stopped after its first two)
        request.settimeout(30)
        try:
            tls = ctx.wrap_socket(request, server_side=True)
        except (OSError, ssl.SSLError):
            return
        tls.settimeout(150)
        self.RequestHandlerClass(tls, client_address, self)


ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain(WORK + '/server.pem', WORK + '/server.key')
ctx.set_alpn_protocols(['http/1.1'])
srv = Server(('127.0.0.1', LISTEN), Front)
srv.serve_forever()
