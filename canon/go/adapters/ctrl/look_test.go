package ctrl

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"testing"
	"time"
)

// looked serves one connection and keeps the parameters of its tree request. takes is what its ping says beyond the identity.
func looked(conn net.Conn, takes string, params chan<- map[string]any) {
	defer func() { _ = conn.Close() }()
	for {
		var header [4]byte
		if _, err := io.ReadFull(conn, header[:]); err != nil {
			return
		}
		body := make([]byte, binary.BigEndian.Uint32(header[:]))
		if _, err := io.ReadFull(conn, body); err != nil {
			return
		}
		var req request
		if json.Unmarshal(body, &req) != nil {
			return
		}
		result := `{"nodes":[]}`
		if req.Method == "ping" {
			result = `{"v":2,"session":"test","epoch":"00000000000000000000000000000000","generation":4` + takes + `}`
		} else {
			var asked map[string]any
			_ = json.Unmarshal(req.Params, &asked)
			params <- asked
		}
		reply := []byte(fmt.Sprintf(`{"jsonrpc":"2.0","id":%d,"result":%s}`, req.ID, result))
		binary.BigEndian.PutUint32(header[:], uint32(len(reply))) //nolint:gosec // fixed test reply
		if _, err := conn.Write(append(header[:], reply...)); err != nil {
			return
		}
	}
}

// A look says how long its caller still waits, so that the observer ends it before the caller gives up, and which reader goes on with it.
// A server from before that closes on members it does not know, so it gets none.
func TestALookSaysWhoLooksAndHowLongItWaits(t *testing.T) {
	t.Parallel()
	const looks = `,"plan":1,"facts":1,"looks":1`
	for name, tc := range map[string]struct {
		takes       string
		wait        time.Duration // the caller's; 0: it sets no end
		look        Look
		least, most float64
	}{
		"no end":                  {looks, 0, Look{}, 24_900, 25_000},
		"two seconds":             {looks, 2 * time.Second, Look{Reader: 7, Hit: true}, 1500, 2000},
		"longer than a call":      {looks, time.Minute, Look{All: true}, 24_900, 25_000},
		"the last moment":         {looks, 300 * time.Millisecond, Look{Reader: 9}, 1000, 1000},
		"a server from before it": {`,"plan":1,"facts":1`, 2 * time.Second, Look{Reader: 7}, 0, 0},
	} {
		for _, persistent := range []bool{false, true} {
			params := make(chan map[string]any, 1)
			dial := func(context.Context) (net.Conn, error) {
				local, remote := net.Pipe()
				go looked(remote, tc.takes, params)
				return local, nil
			}
			var client Client
			var identity Identity
			var err error
			if persistent {
				client = NewPersistent(dial)
				identity, err = client.ConnectedIdentity(t.Context())
			} else {
				identity, client, err = Client{Dial: dial}.Identify(t.Context())
				client.SingleConnectionFence = true
			}
			if err != nil {
				t.Fatal(err)
			}
			ctx, cancel := t.Context(), context.CancelFunc(func() {})
			if tc.wait != 0 {
				ctx, cancel = context.WithTimeout(ctx, tc.wait)
			}
			_, err = client.Look(ctx, identity, tc.look)
			cancel()
			if err != nil {
				t.Fatal(name, err)
			}
			asked := <-params
			wait, _ := asked["wait_ms"].(float64)
			reader, _ := asked["reader"].(float64)
			want := 0
			if tc.most > 0 {
				want = int(tc.look.Reader)
			}
			if wait < tc.least || wait > tc.most || int(reader) != want || asked["all_nodes"] != tc.look.All || asked["hit"] != tc.look.Hit {
				t.Errorf("%s, persistent %t: asked %v", name, persistent, asked)
			}
			if client.persistent != nil {
				client.Retire()
			}
		}
	}
}
