package ctrl

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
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
		if _, err := decodeReply([]byte(raw)); !errors.Is(err, ErrProtocol) {
			t.Errorf("decode %s: %v", raw, err)
		}
	}
}
