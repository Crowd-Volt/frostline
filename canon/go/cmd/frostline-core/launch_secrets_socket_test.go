package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"maps"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/service"
)

func TestSocketLaunchSecretsAdmission(t *testing.T) {
	t.Parallel()
	const ref = `{"secret_env":["TOKEN=key"]}`
	received := make(chan map[string]string, 8)
	handlers := map[string]service.Handler{"up": func(_ context.Context, c *service.Request) (service.Reply, error) {
		received <- c.LaunchSecrets
		return service.Reply{}, nil
	}}
	b := newBoxWith(t, false, time.Second, handlers)
	for name, tc := range map[string]struct {
		values map[string]string
		args   string
	}{
		"raw path":        {args: `{"secrets":"/private/launch.json"}`},
		"raw stdin":       {args: `{"secrets":"-"}`},
		"missing":         {args: ref},
		"extra":           {args: ref, values: map[string]string{"key": "value", "extra": "value"}},
		"mismatched":      {args: ref, values: map[string]string{"other": "value"}},
		"tab":             {args: ref, values: map[string]string{"key": "tab\tvalue"}},
		"newline":         {args: ref, values: map[string]string{"key": "line\nvalue"}},
		"carriage return": {args: ref, values: map[string]string{"key": "line\rvalue"}},
	} {
		t.Run(name, func(t *testing.T) {
			c := call("up", "", tc.args, nil)
			c.LaunchSecrets = tc.values
			r := roundTrip(t, b.sock, c)
			if r.accepted || r.exit == nil || r.exit.Code != 2 {
				t.Fatalf("invalid launch reached admission: %+v", r)
			}
		})
	}
	many := make(map[string]string)
	var refs []string
	for i := range 129 {
		name := fmt.Sprintf("K%d", i)
		refs = append(refs, name+"="+name)
		many[name] = "value"
	}
	largeArgs, err := json.Marshal(map[string][]string{"secret_env": refs})
	must(t, err)
	for _, tc := range []struct {
		values map[string]string
		args   string
	}{
		{values: map[string]string{"key": "nul\x00value"}, args: ref},
		{values: many, args: string(largeArgs)},
	} {
		// Bypass the client's encoder so the server validates the received frame.
		c := call("up", "", tc.args, nil)
		payload, encErr := wire.Encode(c)
		must(t, encErr)
		var fields map[string]json.RawMessage
		must(t, json.Unmarshal(payload, &fields))
		if fields == nil {
			t.Fatal("encoded call is not an object")
		}
		fields["launch_secrets"], encErr = json.Marshal(tc.values)
		must(t, encErr)
		payload, encErr = json.Marshal(fields)
		must(t, encErr)
		conn, dialErr := net.DialUnix("unix", nil, &net.UnixAddr{Name: b.sock, Net: "unix"})
		must(t, dialErr)
		w := wire.NewClientConn(conn)
		t.Cleanup(func() { _ = w.Close() })
		must(t, w.SetReadDeadline(time.Now().Add(5*time.Second)))
		_, writeErr := conn.Write(binary.BigEndian.AppendUint32(nil, uint32(len(payload)))) //nolint:gosec // small test frame
		must(t, writeErr)
		_, writeErr = conn.Write(payload)
		must(t, writeErr)
		if r := collect(t, w); r.accepted {
			t.Fatal("invalid raw frame was accepted")
		}
	}
	if len(received) != 0 {
		t.Fatal("invalid launch reached the handler")
	}
	valid := call("up", "", ref, nil)
	valid.LaunchSecrets = map[string]string{"key": "fixture"}
	if r := roundTrip(t, b.sock, valid); !r.accepted || r.exit == nil || r.exit.Code != 0 {
		t.Fatalf("valid launch was refused: %+v", r)
	}
	select {
	case got := <-received:
		if !maps.Equal(got, valid.LaunchSecrets) {
			t.Fatal("launch secret map was lost in dispatch")
		}
	default:
		t.Fatal("valid launch did not reach the handler")
	}
	if os.Geteuid() != 0 {
		team := newBoxWith(t, true, time.Second, handlers)
		c := call("up", "", `{"app_arg":[{"secret":"key"}]}`, nil)
		c.LaunchSecrets = valid.LaunchSecrets
		r := roundTrip(t, team.sock, c)
		if r.accepted || r.exit == nil || r.exit.Code != 2 || !strings.Contains(r.out, "use --secret-env") {
			t.Fatalf("team secret argument not refused: %+v", r)
		}
	}
}

// lab 5 r19: a member's uploaded app folder, over the socket, reaches the Go `up` and `relaunch` with its descriptor (the admission
// of a folder was written for the legacy bridge and refused the Go verbs' folder as an unknown slot).
func TestSocketAnAppFolderReachesTheGoLaunchVerbs(t *testing.T) {
	t.Parallel()
	got := make(chan string, 8)
	handler := func(verb string) service.Handler {
		return func(_ context.Context, c *service.Request) (service.Reply, error) {
			size := int64(-1)
			if c.InputFile != nil {
				if st, err := c.InputFile.Stat(); err == nil {
					size = st.Size()
				}
			}
			got <- fmt.Sprintf("%s %s %d", verb, c.InputKind, size)
			return service.Reply{}, nil
		}
	}
	b := newBoxWith(t, false, time.Second, map[string]service.Handler{"up": handler("up"), "relaunch": handler("relaunch")})
	path := filepath.Join(t.TempDir(), "source.tar")
	must(t, os.WriteFile(path, []byte("an app folder as a tar"), 0o600))
	input, err := os.Open(path) //nolint:gosec // test fixture
	must(t, err)
	defer func() { _ = input.Close() }()
	for _, tc := range []struct {
		verb, args, slot string
	}{{"up", `{"app":"/caller/Demo.app"}`, "app"}, {"up", `{"target":"/caller/Demo.app"}`, "target"}, {"relaunch", `{"app":"/caller/Demo.app"}`, "app"}} {
		c := call(tc.verb, "", tc.args, nil)
		c.FDs = []wire.FDSpec{{Name: wire.SlotName(tc.slot), Kind: wire.FDInDir}}
		w := dial(t, b.sock)
		must(t, w.Send(c, input))
		if r := collect(t, w); !r.accepted || r.exit == nil || r.exit.Code != 0 {
			t.Fatalf("%s with a folder: %+v", tc.verb, r)
		}
		if want, line := fmt.Sprintf("%s %s 22", tc.verb, wire.FDInDir), <-got; line != want {
			t.Fatalf("%s: the handler saw %q, want %q", tc.verb, line, want)
		}
	}
}
