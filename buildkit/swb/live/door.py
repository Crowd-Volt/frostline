"""flb's side of the connection to the running app (app/FLBLive.m). The app calls; flb gives patches and hears what became of them.

The app and flb prove to each other that they belong together: the copy of the app holds a number and a key that carry.py wrote, the app sends the number and
a random one, flb answers with HMAC-SHA256(key, random number). Without that the app takes no order. An app without our number gets no answer. SOCKET is a
listening one. In a closed room without a network somebody else makes it and hands it in."""
import hashlib
import hmac
import json
import os
import re
import socket
import threading


class Gone(Exception):
    pass


def listening(port=0):
    """A socket on this machine's own address. The phone's apps reach it there."""
    return socket.create_server(('127.0.0.1', port), backlog=4)


def card(port):
    """What the copy of an app carries: its number, its key, and where flb listens."""
    return dict(copy=os.urandom(16).hex(), key=os.urandom(32).hex(), port=port)


class Door:
    """HEARD(numbers) is called when changed parts of a patch have run later, in the thread that listens: the app says it by itself, nobody asks."""

    def __init__(self, sock, heard=lambda numbers: None):
        self.twice = False  # a second app came with the card of the one that is here
        self.sock = sock
        self.heard = heard
        self.cards = {}
        self.line = None
        self.app = {}
        self.turn = 0
        self.said = None
        self.change = threading.Condition()
        self.one = threading.Lock()
        threading.Thread(target=self._answer, daemon=True).start()

    def expect(self, card):
        """Only the app with this card counts from now on. An earlier one is let go, also in the middle of an answer."""
        with self.change:
            self.cards, self.twice = {card['copy']: card['key']}, False
            self._drop(self.line)

    def _drop(self, line):
        """With the lock. LINE's own reader closes it; whoever waits for its answer hears that it is gone."""
        if line:
            try:
                line.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if line is self.line:
            self.line = None
            self.change.notify_all()

    def _answer(self):
        while True:
            try:
                connection, _ = self.sock.accept()
            except OSError:
                return  # the door is closed
            # One that says nothing keeps nobody waiting
            threading.Thread(target=self._listen, args=(connection,), daemon=True).start()

    def _listen(self, connection):
        with connection, connection.makefile('rb') as lines:
            try:
                connection.settimeout(5)
                hello = json.loads(lines.readline(4096))
                number = str(hello.get('number'))
                key = self.cards.get(str(hello.get('copy')))
                if not key or not re.fullmatch('[0-9a-f]{32}', number):
                    return
                connection.sendall(json.dumps(dict(proof=hmac.new(key.encode(), number.encode(), hashlib.sha256).hexdigest())).encode() + b'\n')
                if connection.family != socket.AF_UNIX:
                    connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                connection.settimeout(None)
            except (OSError, ValueError, AttributeError):
                return
            with self.change:
                if self.cards.get(str(hello.get('copy'))) != key:
                    return  # another copy is expected since
                # The same copy on a second phone (two apps of one name started side by side can end like that): the first one keeps the line, else they take it
                # from each other for ever.
                if self.line and hello.get('pid') != self.app.get('pid'):
                    self.twice = True
                    return
                self._drop(self.line)
                self.line, self.app = connection, hello
                self.change.notify_all()
            try:
                while line := lines.readline(1 << 20):
                    said = json.loads(line)
                    if not isinstance(said, dict):
                        break
                    if 'id' not in said:
                        self.heard([n for n in said.get('ran', []) if isinstance(n, int)])
                        continue
                    with self.change:
                        self.said = said
                        self.change.notify_all()
            except (OSError, ValueError):
                pass
            finally:
                with self.change:
                    self._drop(connection)

    def wait(self, seconds):
        """Whether the app is there."""
        with self.change:
            return bool(self.change.wait_for(lambda: self.line, seconds))

    def load(self, image, marks=(), seconds=25, places=False):
        """The app loads the patch IMAGE (none: it only answers) and says when it is on the screen: {'load_ms', 'draw_ms', 'frame_ms'}, or 'error', or 'redraw':
        why nothing was drawn again. 'ran': which of MARKS, the changed parts, have run by then. PLACES: it also says where its page stands."""
        with self.one:
            data = image.read_bytes() if image else b''
            with self.change:
                line, self.said, self.turn = self.line, None, self.turn + 1
            if not line:
                raise Gone('the app is not there')
            try:
                line.sendall(json.dumps(dict(id=self.turn, size=len(data), marks=list(marks), **({'places': True} if places else {}))).encode() + b'\n' + data)
            except OSError as error:
                self._lose(line)
                raise Gone('the app does not take it: %s' % error) from error
            with self.change:
                self.change.wait_for(lambda: self.said or self.line is not line, seconds)
                if self.said and self.said['id'] == self.turn:
                    return self.said
                why = 'the app is gone' if self.line is not line else 'the app answered something else' if self.said else 'the app does not answer in %g s' % seconds
                self._drop(line)
                raise Gone(why)

    def places(self):
        """Where the page stands in the app: {'scrolled': [{'all', 'open', 'zero'}, ...], 'keyboard', 'field', 'caret'}, boxes [x, y, width, height] in points.
        ALL is where a scroll view is, OPEN what no bar and no keyboard covers of it, ZERO where that begins what it holds: it moves when somebody scrolls. None
        when the app does not say it."""
        try:
            return self.load(None, places=True).get('places')
        except Gone:
            return None

    def _lose(self, line):
        with self.change:
            self._drop(line)

    def close(self):
        with self.change:
            self.cards = {}
            self._drop(self.line)
        try:
            self.sock.shutdown(socket.SHUT_RDWR)  # ends the wait in accept(); close() alone does not
        except OSError:
            pass
        self.sock.close()
