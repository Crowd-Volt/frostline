package ctrl

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"testing"
)

func TestCallExchangesFramedV2Request(t *testing.T) {
	client, server := net.Pipe()
	done := make(chan error, 1)
	go func() {
		defer server.Close() //nolint:errcheck // fixture socket
		var lenBytes [4]byte
		if _, err := io.ReadFull(server, lenBytes[:]); err != nil {
			done <- err
			return
		}
		size := binary.BigEndian.Uint32(lenBytes[:])
		if size == 0 || size > maxRequest {
			done <- ErrProtocol
			return
		}
		raw := make([]byte, size)
		if _, err := io.ReadFull(server, raw); err != nil {
			done <- err
			return
		}
		var req request
		if err := json.Unmarshal(raw, &req); err != nil || req.Version != 2 || req.ID != 1 || req.Method != "ping" {
			done <- ErrProtocol
			return
		}
		body := []byte(`{"jsonrpc":"2.0","id":1,"result":{"v":2,"session":"test","epoch":"00000000000000000000000000000000","generation":4}}`)
		binary.BigEndian.PutUint32(lenBytes[:], uint32(len(body))) //nolint:gosec // fixed-size reply fixture
		_, err := server.Write(append(lenBytes[:], body...))
		done <- err
	}()
	c := Client{Dial: func(context.Context) (net.Conn, error) { return client, nil }}
	got, err := c.Ping(t.Context())
	if err != nil || got.Generation != 4 || got.Session != "test" {
		t.Fatalf("ping: %+v, %v", got, err)
	}
	if serverErr := <-done; serverErr != nil {
		t.Fatal(serverErr)
	}
}

func TestDecodeRejectsMalformedReplies(t *testing.T) {
	for _, raw := range []string{
		`{"jsonrpc":"2.0","id":2,"result":{}}`,
		`{"jsonrpc":"2.0","id":1,"result":{},"error":null}`,
		`{"jsonrpc":"2.0","id":1,"result":{"label":"x","label":"y"}}`,
		`{"jsonrpc":"2.0","id":1,"result":{"label":"\ud800"}}`,
		`{"jsonrpc":"2.0","id":1,"result":[]}`,
	} {
		if _, err := decodeReply([]byte(raw), 1); !errors.Is(err, ErrProtocol) {
			t.Errorf("decode %s: %v", raw, err)
		}
	}
}

func TestFencedTreeUsesOneConnectionWhenEnabled(t *testing.T) {
	client, server := net.Pipe()
	defer func() { _ = server.Close() }()
	done := make(chan error, 1)
	go func() {
		defer func() { _ = server.Close() }()
		results := []string{
			`{"v":2,"session":"test","epoch":"00000000000000000000000000000000","generation":4}`,
			`{"nodes":[]}`,
			`{"v":2,"session":"test","epoch":"00000000000000000000000000000000","generation":4}`,
		}
		for i, method := range []string{"ping", "tree", "ping"} {
			var header [4]byte
			if _, err := io.ReadFull(server, header[:]); err != nil {
				done <- err
				return
			}
			size := binary.BigEndian.Uint32(header[:])
			if size == 0 || size > maxRequest {
				done <- ErrProtocol
				return
			}
			raw := make([]byte, size)
			if _, err := io.ReadFull(server, raw); err != nil {
				done <- err
				return
			}
			var req request
			if err := json.Unmarshal(raw, &req); err != nil || req.ID != uint64(i+1) || req.Method != method { //nolint:gosec // fixture has three requests
				done <- ErrProtocol
				return
			}
			body := []byte(fmt.Sprintf(`{"jsonrpc":"2.0","id":%d,"result":%s}`, req.ID, results[i]))
			binary.BigEndian.PutUint32(header[:], uint32(len(body))) //nolint:gosec // fixed test responses
			if _, err := server.Write(append(header[:], body...)); err != nil {
				done <- err
				return
			}
		}
		done <- nil
	}()
	dials := 0
	c := Client{Dial: func(context.Context) (net.Conn, error) {
		dials++
		return client, nil
	}, SingleConnectionFence: true}
	expected := Identity{Session: "test", Epoch: "00000000000000000000000000000000", Generation: 4, Version: 2}
	got, err := c.Tree(t.Context(), expected, true, false)
	if err != nil || string(got) != `{"nodes":[]}` || dials != 1 {
		t.Fatalf("tree result %s, dials %d, error %v", got, dials, err)
	}
	if serveErr := <-done; serveErr != nil {
		t.Fatal(serveErr)
	}
}

func TestInvalidRequestsNeverDial(t *testing.T) {
	dials := 0
	dial := func(context.Context) (net.Conn, error) { dials++; return nil, errors.New("must not dial") }
	for name, client := range map[string]Client{"per request": {Dial: dial}, "single connection": {Dial: dial, SingleConnectionFence: true}} {
		if _, err := client.Call(t.Context(), "tree", json.RawMessage(`[]`)); !errors.Is(err, ErrProtocol) {
			t.Errorf("%s: array params: %v", name, err)
		}
		if _, err := client.Call(t.Context(), "", json.RawMessage(`{}`)); !errors.Is(err, ErrProtocol) {
			t.Errorf("%s: empty method: %v", name, err)
		}
		if _, err := client.fenced(t.Context(), Identity{}, "tree", json.RawMessage(`{"a":1,"a":2}`)); !errors.Is(err, ErrProtocol) {
			t.Errorf("%s: duplicate keys: %v", name, err)
		}
	}
	if dials != 0 {
		t.Fatalf("an invalid request dialed %d times", dials)
	}
}

func TestFencedTransportFailureKeepsItsOwnCause(t *testing.T) {
	client, server := net.Pipe()
	go func() {
		defer func() { _ = server.Close() }()
		answer := func(result string) bool {
			var header [4]byte
			if _, err := io.ReadFull(server, header[:]); err != nil {
				return false
			}
			raw := make([]byte, binary.BigEndian.Uint32(header[:]))
			if _, err := io.ReadFull(server, raw); err != nil {
				return false
			}
			var req request
			if json.Unmarshal(raw, &req) != nil || result == "" {
				return result == "" // an empty answer drops the connection
			}
			body := []byte(fmt.Sprintf(`{"jsonrpc":"2.0","id":%d,"result":%s}`, req.ID, result))
			binary.BigEndian.PutUint32(header[:], uint32(len(body))) //nolint:gosec // fixed test response
			_, err := server.Write(append(header[:], body...))
			return err == nil
		}
		if answer(`{"v":2,"session":"test","epoch":"00000000000000000000000000000000","generation":4}`) {
			answer("") // read the tree request, then hang up
		}
	}()
	c := Client{Dial: func(context.Context) (net.Conn, error) { return client, nil }, SingleConnectionFence: true}
	expected := Identity{Session: "test", Epoch: "00000000000000000000000000000000", Generation: 4, Version: 2}
	_, err := c.Tree(t.Context(), expected, true, false)
	if !errors.Is(err, io.EOF) {
		t.Fatalf("a dropped connection must report the failed tree read, got %v", err)
	}
}
