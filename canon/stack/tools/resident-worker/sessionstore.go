package main

import (
	"context"
	"crypto/rand"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"sync"
	"time"
)

// The session record lives in frostline-core's state store (W2-lifecycle design 2.1). The worker reads it through the core's
// internal verb _session over wire v1 (canon/go/api/wire/SPEC.md): one call per read. While the core cannot answer, the
// worker goes on with the record it read last (a device keeps running while the core is down).

// defaultCoreSocket is the account's own core's socket, where the Python side finds it too (frostline_corecall.CORE_SOCKET);
// a control record may name another (tests).
func defaultCoreSocket() string {
	run := os.Getenv("XDG_RUNTIME_DIR")
	if run == "" {
		run = "/run/user/" + strconv.Itoa(os.Getuid())
	}
	return filepath.Join(run, "frostline", "core.sock")
}

const sessionCallTimeout = 3 * time.Second

// lastRecords holds the document the core answered with last, by socket and key. Callers only read the documents.
var lastRecords sync.Map

type heldRecord struct {
	doc map[string]any
	rev int64
}

// readStoredSession returns the record of session sid, started under key, and its revision: the stored one, or the last one
// read while the core does not answer. found is false when there is none; err means the core did not answer and nothing was
// read before. A swap (bet2 prepared devices, up --state) moves a running session's record to another key: the core's
// `_session get` with the session's id answers that record wherever it is, so the moved session's own reads still find it.
func readStoredSession(socket, key, sid string) (map[string]any, int64, bool, error) {
	doc, rev, found, err := fetchSession(socket, key, sid)
	switch id := socket + "\x00" + key; {
	case err != nil:
		if v, ok := lastRecords.Load(id); ok {
			held := v.(heldRecord) //nolint:forcetypeassert // lastRecords holds heldRecord values only
			return held.doc, held.rev, true, nil
		}
	case found:
		lastRecords.Store(id, heldRecord{doc, rev})
	default:
		lastRecords.Delete(id)
	}
	return doc, rev, found, err
}

// lastSession is the held record for the resume handoff (nil: none): Python starts from it while the core is down.
func lastSession(socket, key string) map[string]any {
	if v, ok := lastRecords.Load(socket + "\x00" + key); ok {
		return v.(heldRecord).doc //nolint:forcetypeassert // lastRecords holds heldRecord values only
	}
	return nil
}

func fetchSession(socket, key, sid string) (doc map[string]any, rev int64, found bool, err error) {
	if socket == "" {
		socket = defaultCoreSocket()
	}
	id := make([]byte, 12)
	if _, err = rand.Read(id); err != nil {
		return nil, 0, false, err
	}
	args := map[string]any{"action": "get", "device": key}
	if expect, merr := json.Marshal(map[string]string{"id": sid}); sid != "" && merr == nil {
		args["expect"] = string(expect)
	}
	call, err := json.Marshal(map[string]any{"t": "call", "v": 1, "id": hex.EncodeToString(id), "verb": "_session",
		"args": args, "reply": "typed", "output": "json",
		"tty": map[string]any{"stdout": false, "stderr": false, "cols": 0}, "env": map[string]any{}, "cwd": "/", "fds": []any{}})
	if err != nil {
		return nil, 0, false, err
	}
	conn, err := (&net.Dialer{Timeout: sessionCallTimeout}).DialContext(context.Background(), "unix", socket) // = net.DialTimeout
	if err != nil {
		return nil, 0, false, err
	}
	defer func() { _ = conn.Close() }()
	_ = conn.SetDeadline(time.Now().Add(sessionCallTimeout))
	head := make([]byte, 4)
	binary.BigEndian.PutUint32(head, uint32(len(call)))
	if _, err = conn.Write(append(head, call...)); err != nil {
		return nil, 0, false, err
	}
	for {
		if _, err = io.ReadFull(conn, head); err != nil {
			return nil, 0, false, err
		}
		n := binary.BigEndian.Uint32(head)
		if n == 0 || n > 4<<20 {
			return nil, 0, false, errors.New("session store: bad frame")
		}
		body := make([]byte, n)
		if _, err = io.ReadFull(conn, body); err != nil {
			return nil, 0, false, err
		}
		var frame struct {
			T      string `json:"t"`
			Code   int    `json:"code"`
			Result struct {
				Doc map[string]any `json:"doc"`
				Rev int64          `json:"rev"`
			} `json:"result"`
		}
		if json.Unmarshal(body, &frame) != nil {
			return nil, 0, false, errors.New("session store: bad reply")
		}
		if frame.T != "exit" {
			continue
		}
		if frame.Code != 0 {
			return nil, 0, false, errors.New("session store: refused")
		}
		return frame.Result.Doc, frame.Result.Rev, frame.Result.Doc != nil, nil
	}
}
