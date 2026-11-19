import io
import struct
import unittest
from tests.test_view import V


def frame(data, fin=False, op=2):
    mask = b'abcd'
    return bytes([(128 if fin else 0) | op, 128 | 126]) + struct.pack('>H', len(data)) + mask + bytes(x ^ mask[i % 4] for i, x in enumerate(data))


class Limits(unittest.TestCase):
    def test_aggregate_fragments(self):
        op, reason = V.ws_read(io.BytesIO(frame(b'x'*600) + frame(b'x'*600, True, 0)), limit=1024)
        self.assertEqual(op, 8)
        self.assertTrue(reason)

    def test_fragment_count(self):
        op, reason = V.ws_read(io.BytesIO(frame(b'', op=2) + frame(b'', op=0)*128 + frame(b'', True, 0)))
        self.assertEqual(op, 8)
        self.assertTrue(reason)

    def test_gesture_samples_duration_and_rate(self):
        b = V.InputBudget()
        b.check(3, {'type': 'begin'}, now=0)
        with self.assertRaisesRegex(ValueError, 'duration'):
            b.check(3, {'type': 'move'}, now=31)
        b = V.InputBudget()
        with self.assertRaisesRegex(ValueError, 'rate'):
            for _ in range(201):
                b.check(6, {}, now=0)
        b = V.InputBudget()
        b.check(3, {'type': 'begin'}, now=0)
        with self.assertRaisesRegex(ValueError, 'samples'):
            for n in range(2049):
                b.check(3, {'type': 'move'}, now=n/100)

    def test_negative_content_length(self):
        handler = object.__new__(V.make_handler(None))
        handler.headers = {'Content-Length': '-1'}
        handler.rfile = io.BytesIO(b'{}')
        with self.assertRaises(ValueError):
            handler._body()

class Admission(unittest.TestCase):
    def test_input_connections_count_and_release(self):
        import threading
        from unittest import mock
        view = mock.Mock(lock=threading.Lock(), viewers={'d': 1}, inputs={'d': 1}, max_viewers=1)
        h = object.__new__(V.make_handler(view))
        h._err = mock.Mock()
        h._input_open = mock.Mock()
        h._input('d', {})
        h._err.assert_called_once_with(429, 'too-many-inputs')
        h._input_open.assert_not_called()
        view.inputs['d'] = 0
        h._input_open.side_effect = OSError('gone')
        with self.assertRaises(OSError):
            h._input('d', {})
        self.assertEqual(view.inputs['d'], 0)
        self.assertEqual(view.viewers['d'], 1)

    def test_semaphore_admission_precedes_thread_and_sets_deadline(self):
        import threading
        from unittest import mock
        server = V.BoundedHTTPServer(('127.0.0.1', 0), V.make_handler(None), max_connections=1)
        self.addCleanup(server.server_close)
        server.shutdown_request = mock.Mock()
        first, excess = mock.Mock(), mock.Mock()
        with mock.patch.object(V.ThreadingHTTPServer, 'process_request') as dispatch:
            server.process_request(first, ('localhost', 1))
            server.process_request(excess, ('localhost', 2))
            dispatch.assert_called_once_with(first, ('localhost', 1))
        first.settimeout.assert_called_once_with(10)
        server.shutdown_request.assert_called_once_with(excess)
        with mock.patch.object(V.ThreadingHTTPServer, 'process_request_thread'):
            server.process_request_thread(first, ('localhost', 1))
        self.assertTrue(server.admission.acquire(blocking=False))

    def test_pending_queue_expires_across_sockets(self):
        from unittest import mock
        q = V.InputQueue(2)
        with mock.patch.object(V.time, 'monotonic', return_value=0):
            q.put_nowait((['key', 'a'], None, None))
            q.put_nowait((['key', 'b'], None, None))
        with mock.patch.object(V.time, 'monotonic', return_value=16):
            q.put_nowait((['key', 'c'], None, None))
            self.assertEqual(q.qsize(), 1)
            self.assertEqual(q.get_nowait()[0], ['key', 'c'])
class PlanLimits(unittest.TestCase):
    def test_device_budget_shared_and_expired_plans_deleted(self):
        import tempfile
        import threading
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            fr = Path(d)
            writers = []
            fake = mock.Mock(PLAN_MAGIC=123)
            with mock.patch.object(V, 'F', return_value=fake), \
                    mock.patch.object(V.PlanWriter, '_ctx', return_value=1), \
                    mock.patch.object(threading.Thread, 'start'):
                for _ in range(2):
                    writers.append(V.PlanWriter(fr, {'id': 's', 'frames': str(fr)}))
                with mock.patch.object(V.time, 'monotonic', return_value=0):
                    for n in range(32):
                        writers[n % 2].write([b'x'])
                    with self.assertRaises(OSError):
                        writers[1].write([b'x'])
                with mock.patch.object(V.time, 'monotonic', return_value=16):
                    with self.assertRaises(OSError):
                        writers[0].write([b'x'])
                self.assertEqual(len(list(fr.glob('frostline-input-plan-*.bin'))), 0)
                self.assertEqual(len(list(fr.glob('frostline-input-plan-*.cancel'))), 32)
