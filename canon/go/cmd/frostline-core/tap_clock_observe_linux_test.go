package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"slices"
	"sync"
	"testing"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/hostfacts"
	"frostline/domain/model"
	"frostline/ports"
)

// residentFake answers ping with one identity and tree with an empty tree, and records the methods asked for.
type residentFake struct { //nolint:govet // read order
	identity ctrl.Identity
	asked    []string
	mu       sync.Mutex
}

func (r *residentFake) dial(context.Context) (net.Conn, error) {
	local, remote := net.Pipe()
	go func() {
		defer func() { _ = remote.Close() }()
		for {
			var header [4]byte
			if _, err := io.ReadFull(remote, header[:]); err != nil {
				return
			}
			body := make([]byte, min(binary.BigEndian.Uint32(header[:]), 1<<20))
			if _, err := io.ReadFull(remote, body); err != nil {
				return
			}
			var asked struct {
				Method string `json:"method"`
				ID     uint64 `json:"id"`
			}
			if json.Unmarshal(body, &asked) != nil {
				return
			}
			r.mu.Lock()
			r.asked = append(r.asked, asked.Method)
			r.mu.Unlock()
			result := []byte(`{"status":"ok","nodes":[]}`)
			if asked.Method == "ping" {
				result, _ = json.Marshal(r.identity)
			}
			reply := fmt.Appendf(nil, `{"jsonrpc":"2.0","id":%d,"result":%s}`, asked.ID, result)
			binary.BigEndian.PutUint32(header[:], uint32(len(reply))) //nolint:gosec // a short test reply
			if _, err := remote.Write(append(header[:], reply...)); err != nil {
				return
			}
		}
	}()
	return local, nil
}

// The settle's fallback sample compares the present record's time with the input's receipt. On a device that lags 30 s after a
// resume, a frame drawn after the input must count as after it, with no accessibility read to stand in for it, and a screen
// not drawn since the input must still be corroborated.
func TestTheSettleSampleOfADeviceThatLagsByThirtySeconds(t *testing.T) {
	const (
		lag    = 30_000 * ms
		resume = 100_000 * ms
		now    = resume + 5_000*ms
		input  = now - 500*ms // the input's receipt, in host time
	)
	for name, test := range map[string]struct { //nolint:govet // table order
		drawn model.MonotonicNS // host time of the last draw
		tree  bool
	}{
		"drawn after the input":     {now - 100*ms, false},
		"not drawn since the input": {input - 1_000*ms, true},
	} {
		e := clockState(t, segment(1, resume, resume-lag), 1)
		e.native.state = e.session.Endpoint.Root
		display := &displayDir{t: t, path: filepath.Join(e.native.state, "frames")}
		if err := os.Mkdir(display.path, 0o700); err != nil {
			t.Fatal(err)
		}
		display.set(7, uint64(test.drawn-lag), [4]int32{0, 300, 402, 200}, "") //nolint:gosec // a positive test time
		e.session.Frames = model.NewGuestPath(display.path)
		e.session.Geometry = model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}
		e.native.clock = hostfacts.MonotonicAt(time.Now(), now)
		resident := &residentFake{identity: ctrl.Identity{Version: 2, Session: "test",
			Epoch: "00000000000000000000000000000000", Generation: 4}}
		e.client, e.identity = ctrl.Client{Dial: resident.dial}, resident.identity

		observation, err := e.Observe(t.Context(), ports.EvidenceRequest{After: input, Render: ports.NoRender,
			Channels: ports.ChannelSet(ports.ChannelActivity, ports.ChannelAX)}, model.Budget{Deadline: now + 60_000*ms})
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		seen, ok := observation.(model.Presented)
		if !ok || seen.PresentedAt != test.drawn {
			t.Fatalf("%s: presented at %d, want the host time %d", name, seen.PresentedAt, test.drawn)
		}
		resident.mu.Lock()
		asked := slices.Clone(resident.asked)
		resident.mu.Unlock()
		if slices.Contains(asked, "tree") != test.tree {
			t.Fatalf("%s: the resident was asked %v", name, asked)
		}
	}
}
