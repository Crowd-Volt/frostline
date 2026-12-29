"""The line between flb and the running app: who may use it, and what happens when one side is gone."""
import hashlib
import hmac
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import load

flb = load('flb')
door = flb.ours('live.door')


class App:
    """What app/FLBLive.m does, without the loading."""

    def __init__(self, port, copy, number='ab' * 16, pid=1):
        self.line = socket.create_connection(('127.0.0.1', port), 5)
        self.read = self.line.makefile('rb')
        self.line.sendall(json.dumps(dict(copy=copy, number=number, pid=pid, app='T')).encode() + b'\n')

    def hear(self):
        return json.loads(self.read.readline() or b'null')

    def answer(self, **said):
        order = self.hear()
        data = self.read.read(order['size'])
        self.line.sendall(json.dumps(dict(dict(id=order['id']), **said)).encode() + b'\n')
        return data

    def close(self):
        self.read.close()
        self.line.close()


class TheDoor(unittest.TestCase):
    def setUp(self):
        sock = door.listening()
        self.port = sock.getsockname()[1]
        self.door = door.Door(sock)
        self.addCleanup(self.door.close)
        self.card = door.card(self.port)
        self.door.expect(self.card)

    def app(self, copy=None, **more):
        app = App(self.port, copy or self.card['copy'], **more)
        self.addCleanup(app.close)
        return app

    def test_only_this_machine_reaches_it(self):
        self.assertEqual(self.door.sock.getsockname()[0], '127.0.0.1')

    def test_an_app_that_comes_while_flb_starts_the_next_one(self):
        """It had proved itself when flb began to wait for another copy. A patch for that one must not go to it."""
        real = hmac.new

        def late(*words):
            self.door.expect(door.card(self.port))
            return real(*words)

        with mock.patch.object(door.hmac, 'new', late):
            app = self.app()
            self.assertIn('proof', app.hear())
            self.assertIsNone(app.hear(), 'the line is closed')
        self.assertIsNone(self.door.line)

    def test_flb_proves_that_it_wrote_the_key(self):
        app = self.app(number='0f' * 16)
        want = hmac.new(self.card['key'].encode(), b'0f' * 16, hashlib.sha256).hexdigest()
        self.assertEqual(app.hear(), dict(proof=want))
        self.assertTrue(self.door.wait(5))
        self.assertEqual(self.door.app['app'], 'T')

    def test_another_app_gets_no_proof(self):
        for strange in (dict(copy='00' * 16), dict(number='short'), dict(number='x' * 32)):
            app = self.app(**strange)
            self.assertIsNone(app.hear())
            self.assertFalse(self.door.wait(0.05))

    def test_what_is_no_greeting_does_not_stop_the_door(self):
        for said in (b'\n', b'[]\n', b'{"copy": {}}\n', b'x' * 5000 + b'\n'):
            with socket.create_connection(('127.0.0.1', self.port), 5) as line:
                line.sendall(said)
        quiet = socket.create_connection(('127.0.0.1', self.port), 5)
        self.addCleanup(quiet.close)
        self.app()
        self.assertTrue(self.door.wait(3), 'one that says nothing keeps nobody waiting')

    def test_a_patch_arrives_whole_and_its_answer_comes_back(self):
        app = self.app()
        app.hear()
        self.assertTrue(self.door.wait(5))
        got = []
        with tempfile.NamedTemporaryFile() as image:
            image.write(bytes(range(256)) * 900)
            image.flush()
            for turn in (1, 2):
                other = threading.Thread(target=lambda: got.append(app.answer(load_ms=3)))
                other.start()
                self.assertEqual(self.door.load(Path(image.name)), dict(id=turn, load_ms=3))
                other.join()
            self.assertEqual(got, [bytes(range(256)) * 900] * 2)

    def test_where_the_page_stands_is_asked_for_by_itself(self):
        app = self.app()
        app.hear()
        self.door.wait(5)
        orders = []

        def answer(**said):
            orders.append(app.hear())
            app.line.sendall(json.dumps(dict(said, id=orders[-1]['id'])).encode() + b'\n')

        for asks, said, want in (
            (self.door.places, dict(places=dict(scrolled=[])), dict(scrolled=[])),
            (self.door.places, {}, None),
            (lambda: self.door.load(None).get('touches'), dict(touches=2), 2),
        ):
            other = threading.Thread(target=answer, kwargs=said)
            other.start()
            self.assertEqual(asks(), want)
            other.join()
        self.assertEqual([o.get('places') for o in orders], [True, True, None])
        self.door.expect(door.card(self.port))
        self.assertIsNone(self.door.places(), 'the app is gone')

    def test_an_answer_to_something_else_is_none(self):
        app = self.app()
        app.hear()
        self.door.wait(5)
        other = threading.Thread(target=lambda: app.answer(id=7))
        other.start()
        with self.assertRaisesRegex(door.Gone, 'something else'):
            self.door.load(None)
        other.join()
        self.assertFalse(self.door.wait(0.05), 'nobody can tell what the next answer would belong to')

    def test_what_ran_later_comes_by_itself_and_is_no_answer(self):
        heard = []
        self.door.heard = heard.append
        app = self.app()
        app.hear()
        self.door.wait(5)
        other = threading.Thread(target=lambda: (app.line.sendall(b'{"ran": [4, "x", 5]}\n'), app.answer(ran=[4])))
        other.start()
        self.assertEqual(self.door.load(None, [4, 5]), dict(id=1, ran=[4]))
        other.join()
        self.assertEqual(heard, [[4, 5]])

    def test_an_app_that_dies_or_hangs_is_said_to_be_gone(self):
        with self.assertRaisesRegex(door.Gone, 'not there'):
            self.door.load(None)
        app = self.app()
        app.hear()
        self.door.wait(5)
        threading.Timer(0.05, app.line.shutdown, (socket.SHUT_RDWR,)).start()
        with self.assertRaises(door.Gone):
            self.door.load(None)
        app = self.app()
        app.hear()
        self.door.wait(5)
        with self.assertRaisesRegex(door.Gone, 'does not answer in 0.05 s'):
            self.door.load(None, seconds=0.05)

    def test_the_next_copy_takes_the_place_of_the_last_one(self):
        app = self.app()
        app.hear()
        self.door.wait(5)
        said = []

        def ask():
            try:
                self.door.load(None, seconds=20)
            except door.Gone as gone:
                said.append(gone)

        # The app has the order and does not answer
        asks = threading.Thread(target=ask)
        asks.start()
        app.hear()
        new = door.card(self.port)
        self.door.expect(new)
        asks.join(5)
        self.assertEqual(len(said), 1)
        self.assertIsNone(self.app().hear(), 'the last copy, started again by a person, takes no patch made for the new one')
        self.app(new['copy']).hear()
        self.assertTrue(self.door.wait(5))

    def test_the_same_copy_on_two_phones(self):
        app = self.app(pid=7)
        app.hear()
        self.assertTrue(self.door.wait(5))
        second = self.app(pid=8)
        second.hear()
        self.assertIsNone(second.hear(), 'it is let go')
        self.assertTrue(self.door.twice)
        other = threading.Thread(target=lambda: app.answer(alive=True))
        other.start()
        self.assertTrue(self.door.load(None)['alive'], 'the first one is still there')
        other.join()
        app.line.close()
        app.read.close()
        time.sleep(0.05)
        self.app(pid=9).hear()
        self.assertTrue(self.door.wait(5), 'started again: the old one is gone')

    def test_the_card_says_nothing_twice(self):
        a, b = door.card(1), door.card(1)
        self.assertEqual({len(a['copy']), len(a['key'])}, {32, 64})
        self.assertFalse({a['copy'], a['key']} & {b['copy'], b['key']})

    def test_a_closed_door_is_closed(self):
        self.door.close()
        with self.assertRaises(OSError):
            socket.create_connection(('127.0.0.1', self.port), 1)


if __name__ == '__main__':
    unittest.main()
