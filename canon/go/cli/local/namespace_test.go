package local

import (
	"encoding/binary"
	"encoding/json"
	"io"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// fakeService answers every request on a unix socket with {"ok": true} and keeps each request it read.
func fakeService(t *testing.T) (socket string, asked func() []map[string]any) {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "nsd") //nolint:usetesting // t.TempDir may be longer than sun_path allows
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	socket = filepath.Join(dir, "nsd.sock")
	listener, err := (&net.ListenConfig{}).Listen(t.Context(), "unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	requests := make(chan map[string]any, 8)
	go func() {
		for {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			var head [4]byte
			if _, err := io.ReadFull(conn, head[:]); err == nil {
				body := make([]byte, binary.BigEndian.Uint32(head[:]))
				if _, err := io.ReadFull(conn, body); err == nil {
					var request map[string]any
					_ = json.Unmarshal(body, &request)
					requests <- request
					reply := []byte(`{"ok":true,"v":1}`)
					binary.BigEndian.PutUint32(head[:], uint32(len(reply))) //nolint:gosec // a fixed reply
					_, _ = conn.Write(append(head[:], reply...))
				}
			}
			_ = conn.Close()
		}
	}()
	return socket, func() []map[string]any {
		var out []map[string]any
		for {
			select {
			case request := <-requests:
				out = append(out, request)
			default:
				return out
			}
		}
	}
}

// namespaceCall runs InNamespace against a fake namespace service and returns what it asked of it.
func namespaceCall(t *testing.T) (kit, path string, asked []map[string]any, args, env []string) {
	t.Helper()
	socket, requests := fakeService(t)
	nsdSocket = socket
	t.Cleanup(func() { nsdSocket = "" })
	kit = t.TempDir()
	path, args, env = InNamespace(kit, []string{"doctor"}, os.Environ())
	return kit, path, requests(), args, env
}

// Every box has one model: a verb the core does not serve runs through the kit's launcher, never beside it, after the account's
// namespace is asked for (ns.up, by the front itself: no Python starts for it). The namespace is the account's: a call under
// another HOME names no state folder at all (it once did, and the service replaced the namespace).
func TestInNamespaceNamesNoStateFolderFromHOME(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	for _, inside := range []string{"", namespaceState} {
		t.Setenv("FROSTLINE_STATE", inside)
		kit, path, asked, args, env := namespaceCall(t)
		if path != kit+"/stack/tools/frostline_launch.py" || len(asked) != 1 || asked[0]["op"] != "ns.up" || asked[0]["kit"] != kit {
			t.Fatalf("FROSTLINE_STATE=%q: path %s, asked %v", inside, path, asked)
		}
		if _, named := asked[0]["state"]; named {
			t.Fatalf("ns.up named a state folder: %v", asked[0])
		}
		want := "enter -- /usr/bin/python3 -B " + kit + "/stack/tools/frostline_client.py doctor"
		if strings.Join(args, " ") != want {
			t.Fatalf("args %v", args)
		}
		if !slices.Contains(env, "FROSTLINE_HOME="+kit) || !slices.Contains(env, "FROSTLINE_STATE=/var/lib/frostline") {
			t.Fatalf("env %v", env)
		}
	}
}

// A folder the person set is named to the service on both requests, so the one that is not the account's is refused and nothing
// runs against the account's state in its place. The verb itself sees one state and one kit, the namespace's: 4.38.18 left the
// person's entry ahead of it, and Python read that one.
func TestInNamespacePassesTheStateFolderThePersonSet(t *testing.T) {
	t.Setenv("FROSTLINE_STATE", "/elsewhere/state/")
	t.Setenv("FROSTLINE_HOME", "/elsewhere/kit")
	kit, _, asked, args, env := namespaceCall(t)
	named := slices.DeleteFunc(slices.Clone(env), func(entry string) bool {
		return !strings.HasPrefix(entry, "FROSTLINE_HOME=") && !strings.HasPrefix(entry, "FROSTLINE_STATE=")
	})
	if !slices.Equal(named, []string{"FROSTLINE_HOME=" + kit, "FROSTLINE_STATE=/var/lib/frostline"}) {
		t.Fatalf("env %v", named)
	}
	if len(asked) != 1 || asked[0]["state"] != "/elsewhere/state" || strings.Join(args[:4], " ") != "enter --state /elsewhere/state --" {
		t.Fatalf("asked %v, args %v", asked, args)
	}
}

// With no service to ask, the launcher's `enter` still runs: it is the one that says why the namespace is not up.
func TestInNamespaceLeavesAMissingServiceToEnter(t *testing.T) {
	nsdSocket = filepath.Join(t.TempDir(), "absent.sock")
	t.Cleanup(func() { nsdSocket = "" })
	kit := t.TempDir()
	path, args, _ := InNamespace(kit, []string{"doctor"}, os.Environ())
	if path != kit+"/stack/tools/frostline_launch.py" || args[0] != "enter" {
		t.Fatalf("path %s args %v", path, args)
	}
	if _, err := os.Stat(kit + "/up"); err == nil {
		t.Fatal("a launcher was run for up")
	}
}
