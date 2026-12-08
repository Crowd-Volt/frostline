package main

import (
	"encoding/binary"
	"encoding/json"
	"io"
	"net"
	"sync"
	"testing"
)

// fakeCore answers the core's internal verb _session get on a unix socket from an in-memory record (wire v1 frames).
type fakeCore struct {
	mu    sync.Mutex
	doc   map[string]any
	rev   int64
	close func() // the core goes down
}

func (c *fakeCore) set(doc map[string]any) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.doc = doc
	c.rev++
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
				if _, err := io.ReadFull(conn, make([]byte, binary.BigEndian.Uint32(head))); err != nil {
					return
				}
				c.mu.Lock()
				result := map[string]any{"doc": c.doc, "rev": c.rev}
				c.mu.Unlock()
				body, _ := json.Marshal(map[string]any{"t": "exit", "code": 0, "result": result})
				binary.BigEndian.PutUint32(head, uint32(len(body)))
				_, _ = conn.Write(append(head, body...))
			}()
		}
	}()
	return c
}
