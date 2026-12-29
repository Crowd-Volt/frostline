package devicehub

import (
	"bufio"
	"bytes"
	"context"
	"crypto/rand"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"strings"
	"testing"
	"time"
)

// wsClient is a test WebSocket client: it masks what it sends, as a browser does.
type wsClient struct {
	conn net.Conn
	r    *bufio.Reader
}

func dialHelper(t *testing.T, h *testHub, device string, headers map[string]string) (*wsClient, reply) {
	t.Helper()
	conn, err := new(net.Dialer).DialContext(context.Background(), "tcp4", h.host)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	key := base64.StdEncoding.EncodeToString([]byte("0123456789abcdef"))
	lines := map[string]string{"Host": h.host, "Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Key": key,
		"Sec-WebSocket-Version": "13", "Authorization": "Bearer " + testToken, "Origin": "http://" + h.host}
	for k, v := range headers {
		lines[k] = v
	}
	req := "GET /vendor/serve-sim/helper/ws?device=" + device + " HTTP/1.1\r\n"
	for k, v := range lines {
		if v != "" {
			req += k + ": " + v + "\r\n"
		}
	}
	if _, err = conn.Write([]byte(req + "\r\n")); err != nil {
		t.Fatal(err)
	}
	r := bufio.NewReader(conn)
	resp, err := http.ReadResponse(r, nil)
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close() // a 101 has no body; a refusal's is not read
	if resp.StatusCode == http.StatusSwitchingProtocols && resp.Header.Get("Sec-WebSocket-Accept") != wsAccept(key) {
		t.Fatal("wrong accept key")
	}
	return &wsClient{conn: conn, r: r}, reply{Header: resp.Header, StatusCode: resp.StatusCode}
}

func (c *wsClient) sendRaw(t *testing.T, first byte, payload []byte, masked bool) {
	t.Helper()
	head := []byte{first}
	maskBit := byte(0)
	if masked {
		maskBit = 0x80
	}
	switch n := len(payload); {
	case n < 126:
		head = append(head, maskBit|byte(n))
	case n <= 0xffff:
		head = binary.BigEndian.AppendUint16(append(head, maskBit|126), uint16(n))
	default:
		head = binary.BigEndian.AppendUint64(append(head, maskBit|127), uint64(n))
	}
	body := append([]byte(nil), payload...)
	if masked {
		var mask [4]byte
		_, _ = rand.Read(mask[:])
		head = append(head, mask[:]...)
		for i := range body {
			body[i] ^= mask[i%4]
		}
	}
	if _, err := c.conn.Write(append(head, body...)); err != nil {
		t.Fatal(err)
	}
}

func (c *wsClient) send(t *testing.T, tag byte, value any) {
	t.Helper()
	body, _ := json.Marshal(value)
	c.sendRaw(t, 0x80|opBinary, append([]byte{tag}, body...), true)
}

// next is the next frame from the hub that is not a ping.
func (c *wsClient) next(t *testing.T) (byte, []byte) {
	t.Helper()
	for {
		_ = c.conn.SetReadDeadline(time.Now().Add(5 * time.Second))
		var head [2]byte
		if _, err := io.ReadFull(c.r, head[:]); err != nil {
			t.Fatalf("read a frame: %v", err)
		}
		if head[1]&0x80 != 0 {
			t.Fatal("the hub masked a frame")
		}
		size := int(head[1] & 0x7f)
		if size == 126 {
			var ext [2]byte
			_, _ = io.ReadFull(c.r, ext[:])
			size = int(binary.BigEndian.Uint16(ext[:]))
		}
		payload := make([]byte, size)
		if _, err := io.ReadFull(c.r, payload); err != nil {
			t.Fatal(err)
		}
		if op := head[0] & 0x0f; op != opPing {
			return op, payload
		}
	}
}

func TestTheHelperSocketAdmitsInputAndSaysTheScreen(t *testing.T) {
	h := startHub(t, "")
	c, resp := dialHelper(t, h, deviceUUID("alpha"), nil)
	if resp.StatusCode != http.StatusSwitchingProtocols {
		t.Fatalf("status %d", resp.StatusCode)
	}
	if op, msg := c.next(t); op != opBinary || !bytes.Equal(msg, []byte{tagAdmitted}) {
		t.Fatalf("first %d %v", op, msg)
	}
	op, msg := c.next(t)
	if op != opBinary || msg[0] != tagScreen || string(msg[1:]) != `{"height":2622,"orientation":"portrait","width":1206}` {
		t.Fatalf("screen %d %q", op, msg)
	}
	live := h.box.nextLive(t)

	c.send(t, msgTouch, map[string]any{"type": "begin", "x": 0.5, "y": 0.25})
	c.send(t, msgTouch, map[string]any{"type": "end", "x": 0.5, "y": 0.25})
	var tap map[string]any
	if err := json.Unmarshal([]byte(live.line(t)), &tap); err != nil || tap["kind"] != "tap" || tap["x"] != 201.0 || tap["y"] != 218.5 ||
		!strings.HasPrefix(fmt.Sprint(tap["owner"]), "panel-") {
		t.Fatalf("tap %v %v", tap, err)
	}

	c.send(t, msgKey, map[string]any{"type": "down", "usage": 11})
	c.send(t, msgKey, map[string]any{"type": "up", "usage": 11})
	c.send(t, msgKey, map[string]any{"type": "down", "usage": 12})
	if line := live.line(t); line != `{"kind":"type","text":"hi","owner":"`+fmt.Sprint(tap["owner"])+`","person":true}` { // typePause after the last key
		t.Fatalf("type %s", line)
	}

	c.send(t, msgButton, map[string]any{"button": "app_switcher"})
	c.send(t, msgButton, map[string]any{"button": "home"})
	c.send(t, msgOrientation, map[string]any{"orientation": "landscape_left"})
	op, msg = c.next(t)
	if op != opBinary || msg[0] != tagScreen || !strings.Contains(string(msg), `"orientation":"landscape_left"`) {
		t.Fatalf("screen after rotate %q", msg)
	}
	var verbs []string
	for _, call := range h.box.called() {
		if !strings.Contains(call, "|device list|") && !strings.Contains(call, "|device hold|") && !strings.Contains(call, "|device release|") {
			verbs = append(verbs, call)
		}
	}
	if fmt.Sprint(verbs) != `[alpha|device home|{"seconds":2} alpha|device rotate|{"orientation":"landscape-left"}]` {
		t.Fatalf("verbs %v", verbs)
	}

	live.frame(1, "JPEG", time.Now()) // a frame of another size is said again
	_, _ = fmt.Fprintf(live.out, `{"frame":2,"w":874,"h":402,"type":"image/jpeg","bytes":4}`+"\nJPEG")
	op, msg = c.next(t)
	if op != opBinary || !strings.Contains(string(msg), `"width":2622`) {
		t.Fatalf("screen after resize %q", msg)
	}
}

func TestTheHelperSocketAnswersPingsAndEndsOnClose(t *testing.T) {
	h := startHub(t, "")
	c, _ := dialHelper(t, h, deviceUUID("beta"), nil)
	c.next(t)
	c.next(t)
	c.sendRaw(t, 0x80|opPing, []byte("hello"), true)
	if op, msg := c.next(t); op != opPong || string(msg) != "hello" {
		t.Fatalf("pong %d %q", op, msg)
	}
	c.sendRaw(t, 0x80|opClose, nil, true)
	if op, _ := c.next(t); op != opClose {
		t.Fatalf("close answered with %d", op)
	}
}

func TestTheHelperSocketRefusesBadFrames(t *testing.T) {
	cases := []struct {
		name    string
		payload []byte
		code    uint16
		first   byte
		masked  bool
	}{
		{"unmasked", []byte{msgTouch}, 1002, 0x80 | opBinary, false},
		{"too large", make([]byte, maxMessage+1), 1009, 0x80 | opBinary, true},
		{"fragment", []byte{msgTouch}, 1003, opBinary, true},
		{"reserved bits", []byte{msgTouch}, 1002, 0xC0 | opBinary, true},
		{"unknown opcode", []byte{msgTouch}, 1002, 0x80 | 0x3, true},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			h := startHub(t, "")
			c, _ := dialHelper(t, h, deviceUUID("alpha"), nil)
			c.next(t)
			c.next(t)
			c.sendRaw(t, tc.first, tc.payload, tc.masked)
			op, msg := c.next(t)
			if op != opClose || len(msg) != 2 || binary.BigEndian.Uint16(msg) != tc.code {
				t.Fatalf("answer %d %v", op, msg)
			}
		})
	}
}

func TestTheHelperSocketKeepsTheGuards(t *testing.T) {
	h := startHub(t, "")
	for _, c := range []struct {
		headers map[string]string
		name    string
		device  string
		status  int
	}{
		{map[string]string{"Authorization": ""}, "no token", deviceUUID("alpha"), http.StatusUnauthorized},
		{map[string]string{"Origin": "https://evil.example"}, "foreign origin", deviceUUID("alpha"), http.StatusForbidden},
		{nil, "unknown device", deviceUUID("gone"), http.StatusNotFound},
		{map[string]string{"Upgrade": ""}, "no upgrade", deviceUUID("alpha"), http.StatusBadRequest},
		{map[string]string{"Sec-WebSocket-Version": "8"}, "old version", deviceUUID("alpha"), http.StatusBadRequest},
		{map[string]string{"Sec-WebSocket-Key": "c2hvcnQ="}, "short key", deviceUUID("alpha"), http.StatusBadRequest},
	} {
		t.Run(c.name, func(t *testing.T) {
			_, resp := dialHelper(t, h, c.device, c.headers)
			if resp.StatusCode != c.status {
				t.Fatalf("status %d, want %d", resp.StatusCode, c.status)
			}
		})
	}
}
