package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/api/local"
	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Several devices per account through the whole pipeline (admit, scope, authz, commit check, handler). `down` is a verb that
// acts on a live device, so a call naming none was resolved to one device before its `--all` was read: with two or more up it
// was refused ("this call names none"), and the operator and every member with two devices could not use `down --all`.

// teamGroup is the users group: the test process's own primary group, which the kernel reports for its end of the socket.
var teamGroup = uint32(os.Getgid()) //nolint:gosec,gochecknoglobals // a gid

// oneAccount is the live account database naming the test's own uid.
type oneAccount struct {
	name string
	uid  uint32
}

func (a oneAccount) Name(uint32) (string, error)       { return a.name, nil }
func (a oneAccount) UID(string) (uint32, error)        { return a.uid, nil }
func (a oneAccount) GroupIDs(uint32) ([]uint32, error) { return []uint32{teamGroup}, nil }

// boxFacts is a team box with the members alice and bob and the operator carol, who each own the devices named after them.
type boxFacts struct{ teamFacts }

func (boxFacts) Owner(device string) (string, bool, error) {
	owner, _, found := strings.Cut(device, "-")
	return owner, found, nil
}

// liveDevices is the scope stage's view of the same records the handler reads.
type liveDevices struct{ h *downHarness }

func (l liveDevices) OwnLive(_ context.Context, account string) ([]string, error) {
	var out []string
	for device := range l.h.docs {
		if strings.HasPrefix(device, account+"-") && l.h.state(device) == "ready" {
			out = append(out, device)
		}
	}
	slices.Sort(out)
	return out, nil
}
func (l liveDevices) RunOwned(_ context.Context, device, account string) (bool, error) {
	return strings.HasPrefix(device, account+"-"), nil
}
func (l liveDevices) Started(_ context.Context, device string) (bool, error) {
	_, found := l.h.docs[device]
	return found, nil
}
func (liveDevices) TimeScale(context.Context, string) (model.TimeScale, error) { return 1, nil }

// threeAccounts is a box with three live devices of carol (the operator), three of alice and two of bob.
func threeAccounts(t *testing.T) *downHarness {
	t.Helper()
	docs := map[string]string{}
	h := newDown(t, docs)
	pid := 5000
	for _, device := range []string{"alice-1", "alice-2", "alice-3", "bob-1", "bob-2", "carol-1", "carol-2", "carol-3"} {
		pid++
		sid := "s-" + device
		docs[device] = fmt.Sprintf(`{"id":%q,"device":%q,"state":"ready","prefix":"/s/dn-%s/p","t_up":1000,"supervisor_pid":%d,"supervisor_t":1099.5}`, sid, device, device, pid)
		dir := filepath.Join(h.proc, strconv.Itoa(pid))
		if err := os.MkdirAll(dir, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, "cmdline"), []byte("python\x00frostline.py\x00_supervise\x00"+sid+"\x00"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	h.stopper.finish = ans(map[string]any{"ok": true, "state": "ended", "down_s": 1.5, "leftover": []any{}, "reaped": []any{}})
	h.stopper.allEnded = ports.AllEnded{Settled: true}
	return h
}

// downCall sends one `down` through a served core on which the test's own process is account (a member, or the operator who is
// in frostline-admin), and returns the exit, the printed object and the host effects.
func downCall(t *testing.T, h *downHarness, account string, role principal.Role, device, raw string, codeMode bool) (wire.Exit, map[string]any) {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	verbs, err := service.ManifestFromSchema(&cat)
	if err != nil {
		t.Fatal(err)
	}
	keep, err := service.ParseEnvKeep([]byte(`["NO_COLOR"]`))
	if err != nil {
		t.Fatal(err)
	}
	down := h.down()
	down.Facts = boxFacts{}
	down.Owners = func(context.Context) (map[string]string, error) { // each device's record names its account
		owners := map[string]string{}
		for device := range h.docs {
			owners[device], _, _ = strings.Cut(device, "-")
		}
		return owners, nil
	}
	natives, err := service.NewNatives(down.Native())
	if err != nil {
		t.Fatal(err)
	}
	uid, group := uint32(os.Getuid()), teamGroup //nolint:gosec // a uid
	policy := local.Policy{SvcUID: uid + 1, UsersGID: &group}
	if role == principal.RoleAdmin {
		policy.AdminUID = &uid
	}
	srv, err := service.NewServer(&service.Config{Admission: local.NewAdmission(local.StaticPolicy(policy), oneAccount{account, uid}), Facts: boxFacts{},
		Sessions: liveDevices{h}, Verbs: verbs, Decoders: service.NativeDecoders(&cat), EnvKeep: keep, Natives: natives,
		Log: slog.New(slog.NewTextHandler(io.Discard, nil))})
	if err != nil {
		t.Fatal(err)
	}
	dir, err := os.MkdirTemp("/tmp", "fld") //nolint:usetesting // t.TempDir may be longer than sun_path allows
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	addr := &net.UnixAddr{Name: filepath.Join(dir, "s"), Net: "unix"}
	l, err := net.ListenUnix("unix", addr)
	if err != nil {
		t.Fatal(err)
	}
	for _, err := range []error{local.PassSenders(l), os.Chmod(addr.Name, 0o600), srv.Step(service.EvOpened), srv.Step(service.EvProbed)} {
		if err != nil {
			t.Fatal(err)
		}
	}
	served := make(chan struct{})
	go func() { defer close(served); _ = srv.Serve(l) }()
	defer func() { srv.Stop(); _ = l.Close(); <-served }()
	conn, err := net.DialUnix("unix", nil, addr)
	if err != nil {
		t.Fatal(err)
	}
	client := wire.NewClientConn(conn)
	defer func() { _ = client.Close() }()
	if err := client.SetReadDeadline(time.Now().Add(20 * time.Second)); err != nil {
		t.Fatal(err)
	}
	call := wire.Call{V: 1, ID: "t1", Verb: "down", Args: json.RawMessage(raw), Device: wire.DeviceID(device), Reply: wire.ReplyText,
		Output: wire.OutputJSON, RunOwnerOnly: codeMode, Cwd: "/"}
	if err := client.Send(call); err != nil {
		t.Fatal(err)
	}
	var out []byte
	for {
		frame, files, err := client.Recv()
		for _, f := range files {
			_ = f.Close()
		}
		if err != nil {
			t.Fatalf("the call ended with no exit: %v (%s)", err, out)
		}
		switch v := frame.(type) {
		case wire.Out:
			out = append(out, v.B64...)
		case wire.Exit:
			obj := map[string]any{}
			if len(out) > 0 {
				if err := json.Unmarshal(out, &obj); err != nil {
					t.Fatalf("not JSON: %q", out)
				}
			}
			return v, obj
		}
	}
}

func stillUp(h *downHarness) []string {
	var up []string
	for device := range h.docs {
		if h.state(device) == "ready" {
			up = append(up, device)
		}
	}
	slices.Sort(up)
	return up
}

func TestDownAllWithSeveralDevicesUpStopsTheCallersThroughThePipeline(t *testing.T) {
	for _, tc := range []struct {
		name, account string
		role          principal.Role
		left          []string
		count         float64
	}{
		{name: "a member with three devices stops those three only", account: "alice", role: principal.RoleMember, count: 3,
			left: []string{"bob-1", "bob-2", "carol-1", "carol-2", "carol-3"}},
		{name: "a member with two", account: "bob", role: principal.RoleMember, count: 2,
			left: []string{"alice-1", "alice-2", "alice-3", "carol-1", "carol-2", "carol-3"}},
		{name: "the operator stops every device of the box", account: "carol", role: principal.RoleAdmin, count: 8},
	} {
		t.Run(tc.name, func(t *testing.T) {
			h := threeAccounts(t)
			exit, obj := downCall(t, h, tc.account, tc.role, "", `{"all":true}`, false)
			if exit.Code != 0 || obj["ok"] != true || obj["count"] != tc.count {
				t.Fatalf("down --all: exit %+v %v", exit, obj)
			}
			if up := stillUp(h); !slices.Equal(up, tc.left) {
				t.Fatalf("still up %v, want %v", up, tc.left)
			}
		})
	}
}

// With nothing ever started (not even the default device) it answers that nothing was up, as stock did, not no-session.
func TestDownAllWithNothingEverStartedSaysNothingWasUp(t *testing.T) {
	h := newDown(t, map[string]string{})
	h.stopper.allEnded = ports.AllEnded{Settled: true}
	exit, obj := downCall(t, h, "alice", principal.RoleMember, "", `{"all":true}`, false)
	if exit.Code != 0 || obj["ok"] != true || obj["count"] != float64(0) || obj["note"] != "nothing of yours was up" {
		t.Fatalf("down --all: exit %+v %v", exit, obj)
	}
}

// What `--all` does not change: with several devices up a plain `down` and a `down --session` that name no device are still
// refused, a named device is still checked against its owner, and a Code Mode run still has to name its device.
func TestDownStillGuessesNoDeviceAndStopsNobodyElses(t *testing.T) {
	for _, tc := range []struct {
		name, account, device, raw, want string
		role                             principal.Role
		codeMode                         bool
	}{
		{name: "plain down", account: "alice", role: principal.RoleMember, raw: `{}`, want: "you have 3 devices up (alice-1, alice-2, alice-3)"},
		{name: "down --session", account: "alice", role: principal.RoleMember, raw: `{"session":"s-alice-2"}`, want: "you have 3 devices up"},
		{name: "the operator's plain down", account: "carol", role: principal.RoleAdmin, raw: `{}`, want: "you have 3 devices up (carol-1, carol-2, carol-3)"},
		{name: "a member names another's device", account: "alice", role: principal.RoleMember, device: "bob-1", raw: `{}`, want: "is not yours"},
		{name: "a member's --all names another's device", account: "alice", role: principal.RoleMember, device: "bob-1", raw: `{"all":true}`, want: "is not yours"},
		{name: "a code-mode down --all with no device", account: "alice", role: principal.RoleMember, raw: `{"all":true}`, codeMode: true,
			want: "a code-mode run reaches only a device its member owns"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			h := threeAccounts(t)
			exit, obj := downCall(t, h, tc.account, tc.role, tc.device, tc.raw, tc.codeMode)
			said := fmt.Sprint(obj["message"])
			if exit.Error != nil {
				said += " " + exit.Error.Message
			}
			if exit.Code == 0 || !strings.Contains(said, tc.want) {
				t.Fatalf("exit %+v %v, want %q", exit, obj, tc.want)
			}
			if len(h.log) != 0 || len(stillUp(h)) != 8 {
				t.Fatalf("a refused down acted: %v, up %v", h.log, stillUp(h))
			}
		})
	}
}

// A named device is still stopped alone, by plain `down` and by `down --session`, while others are up.
func TestDownOfANamedDeviceAmongSeveralStopsThatOne(t *testing.T) {
	for _, raw := range []string{`{}`, `{"session":"s-alice-2"}`} {
		h := threeAccounts(t)
		exit, obj := downCall(t, h, "alice", principal.RoleMember, "alice-2", raw, false)
		if exit.Code != 0 || obj["ok"] != true {
			t.Fatalf("down %s: exit %+v %v", raw, exit, obj)
		}
		if up := stillUp(h); len(up) != 7 || slices.Contains(up, "alice-2") {
			t.Fatalf("down %s left %v", raw, up)
		}
	}
}
