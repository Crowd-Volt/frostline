import unittest
from unittest import mock
from tests.test_view import V


class MappedLoopback(unittest.TestCase):
    def test_mapped_ipv4_loopback_burst_does_not_evict_peers(self):
        server = V.BoundedHTTPServer(('127.0.0.1', 0), V.make_handler(None),
                                     max_connections=8, max_pre_auth=8, per_client=1)
        self.addCleanup(server.server_close)
        self.addCleanup(lambda: [server._release(request) for request in list(server.requests)])
        for address in ('::ffff:127.0.0.1', '::ffff:7f00:2'):
            requests = [mock.Mock() for _ in range(3)]
            with mock.patch.object(V.ThreadingHTTPServer, 'process_request') as dispatch:
                for n, request in enumerate(requests):
                    server.process_request(request, (address, n, 0, 0))
                self.assertEqual(dispatch.call_count, 3)
            for request in requests:
                request.shutdown.assert_not_called()
                server._release(request)
