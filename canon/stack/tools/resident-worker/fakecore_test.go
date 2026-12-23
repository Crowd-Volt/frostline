package main

import (
	"encoding/binary"
	"encoding/json"
	"io"
	"net"
	"os"
	"sync"
	"testing"
)

// fakeCore answers the core's internal verb _session get on a unix socket from an in-memory record (wire v1 frames).
type fakeCore struct {
	mu    sync.Mutex
	doc   map[string]any
	moved map[string]any // the record a swap moved to another key: answered to a get whose expect names its id
	rev   int64
	gets  int    // how many calls asked for the record
	close func() // the core goes down
}

func (c *fakeCore) set(doc map[string]any) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.doc = doc
	c.rev++
}

// asked is how many calls have asked for the record since the last time it was read.
func (c *fakeCore) asked() int {
	c.mu.Lock()
	defer c.mu.Unlock()
	n := c.gets
	c.gets = 0
	return n
}

// shortDir is a new folder for a test that binds a unix socket, short whatever TMPDIR is: the socket's path must fit
// sun_path (107 bytes). t.TempDir does not under a check's rerun, whose TMPDIR is a device run folder
// (/tmp/fpc-XXXXXXXX/x2005/fl-tests-XXXXXXXX/launch/r/tests): "bind: invalid argument" (2026-12-14).
func shortDir(t *testing.T) string {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "flsock")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	return dir
}

func startFakeCore(t *testing.T, sock string) *fakeCore {
	t.Helper()
	l, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = l.Close() })
	c := &fakeCore{close: func() { _ = l.Close() }}
	go func() {
		for {
			conn, err := l.Accept()
			if err != nil {
				return
			}
			go func() {
				defer func() { _ = conn.Close() }()
				head := make([]byte, 4)
				if _, err := io.ReadFull(conn, head); err != nil {
					return
				}
				call := make([]byte, binary.BigEndian.Uint32(head))
				if _, err := io.ReadFull(conn, call); err != nil {
					return
				}
				var req struct {
					Args struct {
						Expect string `json:"expect"`
					} `json:"args"`
				}
				_ = json.Unmarshal(call, &req)
				var expect struct {
					ID string `json:"id"`
				}
				_ = json.Unmarshal([]byte(req.Args.Expect), &expect)
				c.mu.Lock()
				c.gets++
				result := map[string]any{"doc": c.doc, "rev": c.rev}
				if expect.ID != "" && (c.doc == nil || c.doc["id"] != expect.ID) { // the core's Session.moved
					result = map[string]any{"doc": nil}
					if c.moved != nil && c.moved["id"] == expect.ID {
						result = map[string]any{"doc": c.moved, "key": "moved-to", "rev": c.rev}
					}
				}
				c.mu.Unlock()
				body, _ := json.Marshal(map[string]any{"t": "exit", "code": 0, "result": result})
				binary.BigEndian.PutUint32(head, uint32(len(body)))
				_, _ = conn.Write(append(head, body...))
			}()
		}
	}()
	return c
}
