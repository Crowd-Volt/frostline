"""lab 5 r17: the device DNS hook of `frostline forward NAME:PORT` (frostline_fwdnames.py) against a stand-in daemon."""
import array
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import frostline_fwdnames as FN   # noqa: E402
import frostline_forward_lease as FL   # noqa: E402


def request(op, name, shared=False, ctx=b'CTXCTX01', proto=0, rrtype=1):
    body = (b'\0' if shared else b'') + struct.pack('>II', 0x5000, 0)
    body += (struct.pack('>I', proto) + name + b'\0') if op == FN.OP_ADDRINFO else (name + b'\0' + struct.pack('>HH', rrtype, 1))
    return FN.HDR.pack(1, len(body), 0, op, ctx, 0) + body


def read_reply(sock):
    h = b''
    while len(h) < 28:
        h += sock.recv(28 - len(h))
    ver, n, _f, op, ctx, _r = FN.HDR.unpack(h)
    b = b''
    while len(b) < n:
        b += sock.recv(n - len(b))
    flags, _ifx, err = struct.unpack_from('>IIi', b, 0)
    end = b.index(b'\0', 12)
    rrtype, _cls, rdlen = struct.unpack_from('>HHH', b, end + 1)
    return {'op': op, 'ctx': ctx, 'flags': flags, 'err': err, 'name': b[12:end], 'rrtype': rrtype, 'rdata': b[end + 7:end + 7 + rdlen]}


class Daemon:
    """answers every request with error word 0 (on the passed descriptor when there is one) and one reply naming 10.9.8.7"""
    def __init__(self, path):
        self.seen, self.s = [], socket.socket(socket.AF_UNIX)
        self.s.bind(path)
        os.chmod(path, 0o777)
        self.s.listen(8)
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def serve(self, c):
        r = FN.Reader(c)
        while True:
            h = r.take(28)
            if h is None:
                return
            _v, n, _f, op, ctx, _r = FN.HDR.unpack(h)
            body = r.take(n)
            fds = r.fds_upto()
            self.seen.append((op, body, len(fds)))
            if op in (FN.OP_CONNECTION, FN.OP_CANCEL):
                if op == FN.OP_CONNECTION:
                    c.sendall(struct.pack('>i', 0))
                continue
            if fds:
                os.write(fds[0], struct.pack('>i', 0))
                os.close(fds[0])
            else:
                c.sendall(struct.pack('>i', 0))
            c.sendall(FN.reply(FN.REPLY_ADDRINFO if op == FN.OP_ADDRINFO else FN.REPLY_QUERY, ctx, b'real.example', 1, '10.9.8.7'))


class Hook(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.prefix = self.tmp.name
        os.makedirs(os.path.join(self.prefix, 'var/run'))
        self.path = os.path.join(self.prefix, 'var/run/mDNSResponder')
        self.daemon = Daemon(self.path)
        self.names = {'api.example.test': '127.150.1.2'}
        self.hook = FN.NameHook(self.prefix, lambda: self.names, os.path.join(self.prefix, 'lock'))
        self.assertIsNone(self.hook.start())
        self.addCleanup(self.hook.stop)
        self.addCleanup(self.tmp.cleanup)

    def client(self):
        c = socket.socket(socket.AF_UNIX)
        c.settimeout(5)
        c.connect(self.path)
        return c

    def test_mapped_name_is_answered_here_and_never_reaches_the_daemon(self):
        c = self.client()
        c.sendall(request(FN.OP_ADDRINFO, b'API.Example.Test.'))
        self.assertEqual(c.recv(4), b'\0\0\0\0')
        a, b = read_reply(c), read_reply(c)
        self.assertEqual((a['op'], a['rrtype'], a['rdata'], a['err'], a['ctx']), (72, 1, socket.inet_aton('127.150.1.2'), 0, b'CTXCTX01'))
        self.assertTrue(a['flags'] & FN.F_MORE)
        self.assertEqual((b['rrtype'], b['rdata'], b['err']), (28, b'', FN.ERR_NOSUCHRECORD))
        self.assertEqual(self.daemon.seen, [])
        self.assertEqual(self.hook.stats['answered'], 1)

    def test_query_a_and_other_types(self):
        for rrtype, want in ((1, socket.inet_aton('127.150.1.2')), (28, b''), (65, b'')):
            c = self.client()
            c.sendall(request(FN.OP_QUERY, b'api.example.test', rrtype=rrtype))
            self.assertEqual(c.recv(4), b'\0\0\0\0')
            r = read_reply(c)
            self.assertEqual((r['op'], r['rrtype'], r['rdata']), (68, rrtype, want))

    def test_other_names_pass_through_unchanged(self):
        c = self.client()
        req = request(FN.OP_ADDRINFO, b'other.example')
        c.sendall(req)
        self.assertEqual(c.recv(4), b'\0\0\0\0')
        self.assertEqual(read_reply(c)['rdata'], socket.inet_aton('10.9.8.7'))
        self.assertEqual(self.daemon.seen, [(FN.OP_ADDRINFO, req[28:], 0)])

    def test_shared_connection_error_word_goes_to_the_passed_descriptor(self):
        c = self.client()
        c.sendall(FN.HDR.pack(1, 0, 0, FN.OP_CONNECTION, b'\0' * 8, 0))
        self.assertEqual(c.recv(4), b'\0\0\0\0')
        for name, want, seen in ((b'api.example.test', '127.150.1.2', 1), (b'other.example', '10.9.8.7', 2)):
            mine, theirs = socket.socketpair()
            mine.settimeout(5)
            req = request(FN.OP_ADDRINFO, name, shared=True, proto=1, ctx=name[:8])
            c.sendall(req[:-1])
            c.sendmsg([req[-1:]], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', [theirs.fileno()]).tobytes())])
            theirs.close()
            self.assertEqual(mine.recv(4), b'\0\0\0\0')
            r = read_reply(c)
            self.assertEqual((r['rdata'], r['ctx']), (socket.inet_aton(want), name[:8]))
            self.assertEqual(len(self.daemon.seen), seen)
        self.assertEqual(self.daemon.seen[1][2], 1)   # the daemon got the descriptor with the passed-on request
        c.sendall(FN.HDR.pack(1, 0, 0, FN.OP_CANCEL, b'api.exam', 0))   # cancel of the one answered here: swallowed
        c.sendall(FN.HDR.pack(1, 0, 0, FN.OP_CANCEL, b'other.ex', 0))
        end = time.time() + 5
        while len(self.daemon.seen) < 3 and time.time() < end:
            time.sleep(0.01)
        self.assertEqual([x[0] for x in self.daemon.seen], [FN.OP_CONNECTION, FN.OP_ADDRINFO, FN.OP_CANCEL])

    def test_bytes_that_are_not_the_protocol_are_piped_not_dropped(self):
        c = self.client()
        junk = b'\xff' * 28 + b'hello'
        c.sendall(junk)
        end = time.time() + 5
        while self.hook.stats['raw'] < 1 and time.time() < end:
            time.sleep(0.01)
        self.assertEqual(self.hook.stats['raw'], 1)

    def test_a_name_that_leaves_the_map_is_passed_on_at_once(self):
        self.names.clear()
        c = self.client()
        c.sendall(request(FN.OP_ADDRINFO, b'api.example.test'))
        self.assertEqual(c.recv(4), b'\0\0\0\0')
        self.assertEqual(read_reply(c)['rdata'], socket.inet_aton('10.9.8.7'))

    def test_stop_puts_the_daemon_socket_back(self):
        ino = os.stat(os.path.join(self.prefix, 'var/run', FN.REAL)).st_ino
        self.assertTrue(self.hook.installed())
        self.hook.stop()
        self.assertEqual(os.stat(self.path).st_ino, ino)
        self.assertEqual(sorted(os.listdir(os.path.join(self.prefix, 'var/run'))), ['mDNSResponder'])

    def test_second_hook_is_busy_and_a_dead_hook_is_repaired(self):
        other = FN.NameHook(self.prefix, lambda: {}, os.path.join(self.prefix, 'lock'))
        self.assertEqual(other.start(), 'busy')
        real = os.stat(os.path.join(self.prefix, 'var/run', FN.REAL)).st_ino
        self.hook.listener.shutdown(socket.SHUT_RDWR)
        self.hook.listener.close()             # the holder dies without cleaning up: its socket path is dead
        os.close(self.hook.lockfd)
        self.hook.lockfd = self.hook.listener = None
        self.hook.dirfd, dirfd = None, self.hook.dirfd
        os.close(dirfd)
        self.assertIsNone(other.start())
        self.addCleanup(other.stop)
        self.assertEqual(os.stat(os.path.join(self.prefix, 'var/run', FN.REAL)).st_ino, real)
        c = self.client()
        c.sendall(request(FN.OP_ADDRINFO, b'x.example'))
        self.assertEqual(c.recv(4), b'\0\0\0\0')


class LowPort(unittest.TestCase):
    def test_only_device_addresses(self):
        for ok in ('127.128.155.199', '127.100.0.1', '127.199.255.254'):
            self.assertTrue(FL.ADDR_RE.fullmatch(ok), ok)
        for bad in ('127.0.0.1', '127.200.1.1', '127.150.1.255', '127.150.1.0', '127.150.01.5', '192.0.2.4', '0.0.0.0', '127.150.1.5 '):
            self.assertFalse(FL.ADDR_RE.fullmatch(bad), bad)


if __name__ == '__main__':
    unittest.main()
