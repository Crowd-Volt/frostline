package arbiter

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/internal/procfacts"
)

// fakeService is an in-process stand-in for the namespace service: it reads one request per connection, hands it to answer, and
// writes what answer returns (with descriptors on the first bytes of the reply when it gives some).
type fakeService struct {
	seen chan map[string]any
	path string
}

type fakeReply struct {
	body []byte // the message as JSON; written with a length prefix
	fds  []int
	raw  []byte // written as is instead of a framed body, when set
}

func startFake(t *testing.T, answer func(request map[string]any) fakeReply) *fakeService {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "arb") //nolint:usetesting // t.TempDir may be longer than sun_path allows
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	f := &fakeService{path: filepath.Join(dir, "nsd.sock"), seen: make(chan map[string]any, 16)}
	var lc net.ListenConfig
	listener, err := lc.Listen(t.Context(), "unix", f.path)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	go func() {
		for {
			conn, aerr := listener.Accept()
			if aerr != nil {
				return
			}
			go func() {
				defer func() { _ = conn.Close() }()
				head := make([]byte, 4)
				if _, rerr := io.ReadFull(conn, head); rerr != nil {
					return
				}
				body := make([]byte, binary.BigEndian.Uint32(head))
				if _, rerr := io.ReadFull(conn, body); rerr != nil {
					return
				}
				var request map[string]any
				if json.Unmarshal(body, &request) != nil {
					return
				}
				f.seen <- request
				reply := answer(request)
				payload := reply.raw
				if payload == nil {
					payload = append(binary.BigEndian.AppendUint32(nil, uint32(len(reply.body))), reply.body...) //nolint:gosec // a test message
				}
				if unix, isUnix := conn.(*net.UnixConn); isUnix && len(reply.fds) > 0 {
					_, _, _ = unix.WriteMsgUnix(payload, syscall.UnixRights(reply.fds...), nil)
				} else {
					_, _ = conn.Write(payload)
				}
			}()
		}
	}()
	return f
}

func ok(body string) fakeReply { return fakeReply{body: []byte(body)} }

func ctx5(t *testing.T) context.Context {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	t.Cleanup(cancel)
	return ctx
}

func TestCallSendsTheWireEnvelopeAndReadsTheReply(t *testing.T) {
	f := startFake(t, func(map[string]any) fakeReply { return ok(`{"ok":true,"team":false}`) })
	client := &Client{Socket: f.path}
	got, err := client.TeamShow(ctx5(t))
	if err != nil || got.Team {
		t.Fatalf("show: %+v %v", got, err)
	}
	request := <-f.seen
	if request["v"] != float64(1) || request["op"] != "team.show" || len(request) != 2 {
		t.Fatalf("request %v", request)
	}
}

func TestTeamShowOfAMember(t *testing.T) {
	f := startFake(t, func(map[string]any) fakeReply {
		return ok(`{"ok":true,"team":true,"member":{"name":"alice","uid":1001,"port":7401,"slots":6,"admin":true},"held":2,"box_held":5,"box_slots":24}`)
	})
	got, err := (&Client{Socket: f.path}).TeamShow(ctx5(t))
	if err != nil || !got.Team || got.Member == nil || got.Member.Name != "alice" || got.Member.Port != 7401 || !got.Member.Admin || got.Held != 2 || got.BoxHeld != 5 || got.BoxSlots != 24 {
		t.Fatalf("show: %+v %v", got, err)
	}
}

func TestRefusalIsATypedError(t *testing.T) {
	f := startFake(t, func(map[string]any) fakeReply {
		return ok(`{"ok":false,"err":"you are not on the team: ask an administrator to run sudo frostline team add bob","code":"not-member"}`)
	})
	_, err := (&Client{Socket: f.path}).SlotStatus(ctx5(t))
	var refusal *Refusal
	if !errors.As(err, &refusal) || refusal.Code != CodeNotMember || !strings.Contains(refusal.Message, "team add bob") || refusal.Op != "slot.status" {
		t.Fatalf("err %v", err)
	}
	if !IsCode(err, CodeNotMember) || IsCode(err, CodeSlots) || err == nil || err.Error() != refusal.Message {
		t.Fatalf("IsCode / Error: %v", err)
	}
	if IsCode(errors.New("x"), CodeNotMember) {
		t.Fatal("a plain error is no refusal")
	}
}

func TestForwardRefusalKeepsItsKind(t *testing.T) {
	f := startFake(t, func(map[string]any) fakeReply {
		return ok(`{"ok":false,"err":"too many forwards","code":"forward","kind":"limit"}`)
	})
	_, err := (&Client{Socket: f.path}).Call(ctx5(t), "forward.lease", Fields{"device": String("d1")})
	var refusal *Refusal
	if !errors.As(err, &refusal) || refusal.Code != CodeForward || refusal.Kind != "limit" {
		t.Fatalf("err %v", err)
	}
}

func TestTypedRequests(t *testing.T) {
	f := startFake(t, func(request map[string]any) fakeReply {
		switch request["op"] {
		case "slot.status":
			return ok(`{"ok":true,"free":false,"code":"slots","why":"alice holds 6 of 6","held":6,"slots":6,"box_held":10,"box_slots":24}`)
		case "devices.list":
			return ok(`{"ok":true,"devices":[{"member":"alice","uid":1001,"unit":"u.service","device":"d1","pid":42,"since":1700000000.5,"kind":"supervise"},{"member":"bob","uid":1002,"unit":"v","device":"d2","pid":43,"since":"2026-12-01T10:00:00Z","kind":"supervise"}]}`)
		case "team.ls":
			return ok(`{"ok":true,"box_slots":24,"box_held":7,"members":[{"name":"alice","uid":1001,"port":7401,"slots":6,"admin":true,"held":2,"serve":"active"}]}`)
		case "team.add":
			return ok(`{"ok":true,"member":{"name":"alice","uid":1001,"port":7401,"slots":6,"admin":false,"pin":"` + strings.Repeat("ab", 32) + `","serve":"active"}}`)
		case "team.remove":
			return ok(`{"ok":true,"removed":"alice","ended":{"devices":2}}`)
		case "team.set":
			if _, box := request["box_slots"]; box {
				return ok(`{"ok":true,"box_slots":12,"processes":"failed: could not remount /proc: busy"}`)
			}
			return ok(`{"ok":true,"name":"alice","uid":1001,"port":7401,"slots":3,"admin":true}`)
		case "team.enroll":
			return ok(`{"ok":true,"result":{"code":"AAAA","id":"0123456789ab"}}`)
		}
		return ok(`{"ok":false,"err":"no such op","code":"bad-request"}`)
	})
	c, ctx := &Client{Socket: f.path, RootSocket: f.path}, ctx5(t)

	status, err := c.SlotStatus(ctx)
	if err != nil || status.Free || status.Code != "slots" || status.Held != 6 || status.BoxSlots != 24 || !strings.Contains(status.Why, "6 of 6") {
		t.Fatalf("slot.status %+v %v", status, err)
	}
	devices, err := c.Devices(ctx, true)
	if err != nil || len(devices) != 2 || devices[0].Member != "alice" || devices[0].Since.Unix() != 1700000000 || devices[1].Since.Year() != 2026 || devices[1].Device != "d2" {
		t.Fatalf("devices.list %+v %v", devices, err)
	}
	if request := <-f.seen; request["op"] != "slot.status" {
		t.Fatalf("first request %v", request)
	}
	if request := <-f.seen; request["op"] != "devices.list" || request["all"] != true {
		t.Fatalf("devices request %v", request)
	}
	list, err := c.TeamLs(ctx)
	if err != nil || list.BoxSlots != 24 || list.BoxHeld != 7 || len(list.Members) != 1 || list.Members[0].Held != 2 || list.Members[0].Serve != ServeActive {
		t.Fatalf("team.ls %+v %v", list, err)
	}
	member, err := c.TeamAdd(ctx, "alice")
	if err != nil || member.Port != 7401 || member.Pin != strings.Repeat("ab", 32) || member.Serve != ServeActive {
		t.Fatalf("team.add %+v %v", member, err)
	}
	removed, err := c.TeamRemove(ctx, "alice", true, true)
	if err != nil || removed.Removed != "alice" || removed.Ended.Devices != 2 {
		t.Fatalf("team.remove %+v %v", removed, err)
	}
	if request := drainTo(f, "team.remove"); request["name"] != "alice" || request["force"] != true || request["wait"] != true {
		t.Fatalf("remove request %v", request)
	}
	slots, admin := 3, true
	set, err := c.TeamSetMember(ctx, "alice", &slots, &admin)
	if err != nil || set.Slots != 3 || !set.Admin || set.Name != "alice" {
		t.Fatalf("team.set member %+v %v", set, err)
	}
	if request := <-f.seen; request["slots"] != float64(3) || request["admin"] != true || request["name"] != "alice" {
		t.Fatalf("set request %v", request)
	}
	if _, err = c.TeamSetMember(ctx, "alice", nil, nil); err != nil {
		t.Fatal(err)
	}
	if request := <-f.seen; len(request) != 3 { // v, op, name only
		t.Fatalf("set request without options carries %v", request)
	}
	box, err := c.TeamSetBox(ctx, 12, "")
	if err != nil || box.Slots != 12 || box.Processes != "failed: could not remount /proc: busy" {
		t.Fatalf("team.set box %+v %v", box, err)
	}
	if request := <-f.seen; request["box_slots"] != float64(12) || request["name"] != nil {
		t.Fatalf("box request %v", request)
	}
	if _, err = c.TeamSetBox(ctx, 8, "alice"); err != nil {
		t.Fatal(err)
	}
	if request := <-f.seen; request["box_slots"] != float64(8) || request["init"] != "alice" {
		t.Fatalf("init request %v", request)
	}
	result, err := c.TeamEnroll(ctx, "alice", EnrollMint, "alice")
	if err != nil || !strings.Contains(string(result), `"id":"0123456789ab"`) {
		t.Fatalf("team.enroll %s %v", result, err)
	}
	if request := <-f.seen; request["action"] != "mint" || request["value"] != "alice" || request["name"] != "alice" {
		t.Fatalf("enroll request %v", request)
	}
}

// drainTo reads requests until one is for op.
func drainTo(f *fakeService, op string) map[string]any {
	for request := range f.seen {
		if request["op"] == op {
			return request
		}
	}
	return nil
}

func TestEnrollResultAsJSONText(t *testing.T) {
	f := startFake(t, func(map[string]any) fakeReply {
		return ok(`{"ok":true,"result":"{\"code\":\"BBBB\"}"}`)
	})
	result, err := (&Client{RootSocket: f.path}).TeamEnroll(ctx5(t), "alice", EnrollMint, "alice")
	var m map[string]string
	if err != nil || json.Unmarshal(result, &m) != nil || m["code"] != "BBBB" {
		t.Fatalf("result %s %v", result, err)
	}
}

func TestEnrollWithoutAResultIsAProtocolError(t *testing.T) {
	f := startFake(t, func(map[string]any) fakeReply { return ok(`{"ok":true}`) })
	if _, err := (&Client{RootSocket: f.path}).TeamEnroll(ctx5(t), "a", EnrollMint, "a"); !errors.Is(err, ErrProtocol) {
		t.Fatalf("err %v", err)
	}
}

// A reply may carry descriptors on its first bytes (the forward lease's listener); Call hands them to the caller.
func TestReplyCarriesDescriptors(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "marker")
	if err := os.WriteFile(marker, []byte("through the socket"), 0o600); err != nil {
		t.Fatal(err)
	}
	file, err := os.Open(marker) //nolint:gosec // the test's own file
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	fd := int(file.Fd())
	f := startFake(t, func(map[string]any) fakeReply {
		return fakeReply{body: []byte(`{"ok":true,"addr":"127.100.0.2","high":41000}`), fds: []int{fd}}
	})
	reply, err := (&Client{Socket: f.path}).Call(ctx5(t), "forward.lease", Fields{"device": String("d1"), "id": String("rn-1"), "port": Int(8081)})
	if err != nil {
		t.Fatal(err)
	}
	defer reply.Close()
	if len(reply.FDs) != 1 {
		t.Fatalf("got %d descriptors", len(reply.FDs))
	}
	data, err := io.ReadAll(reply.FDs[0])
	if err != nil || string(data) != "through the socket" {
		t.Fatalf("descriptor reads %q %v", data, err)
	}
	if addr, ok := reply.String("addr"); !ok || addr != "127.100.0.2" {
		t.Fatalf("addr %q %t", addr, ok)
	}
	if high, ok := reply.Int("high"); !ok || high != 41000 {
		t.Fatalf("high %d %t", high, ok)
	}
	if _, ok := reply.Int("addr"); ok {
		t.Fatal("text read as a number")
	}
	if _, ok := reply.String("absent"); ok {
		t.Fatal("an absent field read as text")
	}
}

// The descriptors ride on the first bytes only: a message the kernel splits (the length prefix first) still delivers them.
func TestDescriptorsSurviveASplitFirstRead(t *testing.T) {
	file, err := os.Open(os.DevNull)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	fd := int(file.Fd())
	f := startFake(t, func(map[string]any) fakeReply {
		body := []byte(`{"ok":true,"n":1}`)
		return fakeReply{raw: append(binary.BigEndian.AppendUint32(nil, uint32(len(body))), body...), fds: []int{fd}} //nolint:gosec // a test message
	})
	reply, err := (&Client{Socket: f.path}).Call(ctx5(t), "x", nil)
	if err != nil || len(reply.FDs) != 1 {
		t.Fatalf("reply %+v %v", reply, err)
	}
	reply.Close()
}

func TestRefusalClosesItsDescriptors(t *testing.T) {
	file, err := os.Open(os.DevNull)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	fd := int(file.Fd())
	f := startFake(t, func(map[string]any) fakeReply {
		return fakeReply{body: []byte(`{"ok":false,"err":"no","code":"forward"}`), fds: []int{fd}}
	})
	reply, err := (&Client{Socket: f.path}).Call(ctx5(t), "forward.lease", nil)
	if !IsCode(err, CodeForward) || len(reply.FDs) != 0 {
		t.Fatalf("reply %+v err %v", reply, err)
	}
}

func TestMalformedRepliesAreProtocolErrors(t *testing.T) {
	for name, reply := range map[string]fakeReply{
		"not json":      {body: []byte(`nope`)},
		"not an object": {body: []byte(`[1]`)},
		"no ok":         {body: []byte(`{"team":false}`)},
		"too large":     {raw: binary.BigEndian.AppendUint32(nil, 2<<20)},
	} {
		f := startFake(t, func(map[string]any) fakeReply { return reply })
		if _, err := (&Client{Socket: f.path}).Call(ctx5(t), "hello", nil); !errors.Is(err, ErrProtocol) {
			t.Errorf("%s: err %v", name, err)
		}
	}
}

func TestServiceClosingWithoutAnswerIsAnError(t *testing.T) {
	f := startFake(t, func(map[string]any) fakeReply { return fakeReply{raw: []byte{}} })
	if _, err := (&Client{Socket: f.path}).Call(ctx5(t), "hello", nil); err == nil || errors.Is(err, ErrProtocol) {
		t.Fatalf("err %v", err)
	}
}

// The service refuses a call past its bound without reading it, and closes. The caller said "broken pipe" and never the reason.
func TestARefusalFromBeforeTheRequestWasReadIsHeard(t *testing.T) {
	path := startFake(t, nil).path + ".busy"
	var lc net.ListenConfig
	listener, err := lc.Listen(t.Context(), "unix", path)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	closed := make(chan struct{})
	go func() {
		defer close(closed)
		if conn, aerr := listener.Accept(); aerr == nil {
			body := `{"ok":false,"err":"too many","code":"busy"}`
			_, _ = conn.Write(append(binary.BigEndian.AppendUint32(nil, uint32(len(body))), body...)) //nolint:gosec // a test message
			_ = conn.Close()
		}
	}()
	conn, err := Dial(ctx5(t), path)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	<-closed
	var refusal *Refusal
	if _, err = conn.Call(ctx5(t), "hello", nil); !errors.As(err, &refusal) || refusal.Code != "busy" || refusal.Message != "too many" {
		t.Fatalf("err %v", err)
	}
}

func TestUnreachableServiceSaysHowToLookAtIt(t *testing.T) {
	_, err := (&Client{Socket: filepath.Join(t.TempDir(), "absent.sock")}).TeamShow(ctx5(t))
	if err == nil || !errors.Is(err, ErrUnreachable) || !strings.Contains(err.Error(), "frostline-nsd.socket") {
		t.Fatalf("err %v", err)
	}
}

func TestCancelledContextEndsACallThatWaits(t *testing.T) {
	release := make(chan struct{})
	f := startFake(t, func(map[string]any) fakeReply {
		<-release
		return ok(`{"ok":true}`)
	})
	t.Cleanup(func() { close(release) })
	ctx, cancel := context.WithCancel(context.Background())
	time.AfterFunc(50*time.Millisecond, cancel)
	_, err := (&Client{Socket: f.path}).Call(ctx, "hello", nil)
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("err %v", err)
	}
}

func TestInstantReadsBothForms(t *testing.T) {
	var got struct {
		A, B, C Instant
	}
	if err := json.Unmarshal([]byte(`{"A":1700000000,"B":"2026-12-01T10:00:00Z","C":null}`), &got); err != nil {
		t.Fatal(err)
	}
	if got.A.Unix() != 1700000000 || got.B.Hour() != 10 || !got.C.IsZero() {
		t.Fatalf("%+v", got)
	}
	if err := json.Unmarshal([]byte(`{"A":"soon"}`), &got); err == nil {
		t.Fatal("a word is no time")
	}
}

// root's operations go to the root socket and nowhere else: a client whose shared socket is up and whose root socket is not cannot ask them.
func TestRootOperationsAreAskedOfTheRootSocketOnly(t *testing.T) {
	t.Parallel()
	shared := startFake(t, func(map[string]any) fakeReply { return ok(`{"ok":true,"member":{"name":"alice"}}`) })
	root := startFake(t, func(request map[string]any) fakeReply {
		op, _ := request["op"].(string)
		return ok(`{"ok":true,"member":{"name":"alice","slots":2},"op":"` + op + `"}`)
	})
	c := &Client{Socket: shared.path, RootSocket: root.path}
	if _, err := c.TeamAdd(ctx5(t), "alice"); err != nil {
		t.Fatal(err)
	}
	if _, err := c.TeamRemove(ctx5(t), "alice", false, true); err != nil {
		t.Fatal(err)
	}
	two := 2
	if _, err := c.TeamSetMember(ctx5(t), "alice", &two, nil); err != nil {
		t.Fatal(err)
	}
	if _, err := c.TeamSetBox(ctx5(t), 24, ""); err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"team.add", "team.remove", "team.set", "team.set"} {
		if got := <-root.seen; got["op"] != want {
			t.Errorf("root socket saw %v, want %s", got["op"], want)
		}
	}
	select {
	case got := <-shared.seen:
		t.Errorf("the shared socket saw %v: root's operations never go there", got["op"])
	default:
	}
	// and without a root socket they cannot be asked at all
	lonely := &Client{Socket: shared.path, RootSocket: filepath.Join(t.TempDir(), "none.sock")}
	if _, err := lonely.TeamAdd(ctx5(t), "alice"); !errors.Is(err, ErrUnreachable) {
		t.Errorf("team.add without a root socket: %v", err)
	}
	// the members' own operations still use the shared one
	if _, err := c.TeamShow(ctx5(t)); err != nil {
		t.Fatal(err)
	}
	if got := <-shared.seen; got["op"] != "team.show" {
		t.Errorf("shared socket saw %v", got["op"])
	}
}

// slot.status's `pressure` object is the service's report of the caller's slice; a service that predates it leaves it nil.
func TestSlotStatusDecodesTheSlicesPressureWarning(t *testing.T) {
	t.Parallel()
	var withWarn, without SlotStatus
	if err := json.Unmarshal([]byte(`{"free":true,"held":2,"pressure":{"psi":true,"high_events_5m":4,"warn":"re-reading files"}}`), &withWarn); err != nil {
		t.Fatal(err)
	}
	if withWarn.Pressure == nil || withWarn.Pressure.Warn != "re-reading files" {
		t.Errorf("pressure %+v", withWarn.Pressure)
	}
	if err := json.Unmarshal([]byte(`{"free":true,"held":2}`), &without); err != nil || without.Pressure != nil {
		t.Errorf("an older service: %+v, %v", without.Pressure, err)
	}
}

// An answer about several tasks is one only when it says that its tables are the rows over the folders asked about, and has every
// task in its place: any other is an error, never a table that lacks rows.
func TestViewsReadsOnlyAWholeAnswer(t *testing.T) {
	const one, two = `{"pid":5,"ino":50,"tgid":5,"state":"S","start":"9","cgroup":"/c","table":0}`, `{"pid":6,"ino":60,"gone":true}`
	const over, tables = `"over":["/a","/b"]`, `"tables":["row\n"]`
	for _, tc := range []struct {
		name, reply string
		ok          bool
	}{
		{"whole", `{"ok":true,` + over + `,"tasks":[` + one + `,` + two + `],` + tables + `}`, true},
		{"no mark", `{"ok":true,"tasks":[` + one + `,` + two + `],` + tables + `}`, false},
		{"the rows over other folders", `{"ok":true,"over":["/a","/c"],"tasks":[` + one + `,` + two + `],` + tables + `}`, false},
		{"the rows over one of them", `{"ok":true,"over":["/a"],"tasks":[` + one + `,` + two + `],` + tables + `}`, false},
		{"a task left out", `{"ok":true,` + over + `,"tasks":[` + one + `],` + tables + `}`, false},
		{"one too many", `{"ok":true,` + over + `,"tasks":[` + one + `,` + two + `,` + two + `],` + tables + `}`, false},
		{"another order", `{"ok":true,` + over + `,"tasks":[` + two + `,` + one + `],` + tables + `}`, false},
		{"another inode", `{"ok":true,` + over + `,"tasks":[` + strings.Replace(one, "50", "51", 1) + `,` + two + `],` + tables + `}`, false},
		{"no table", `{"ok":true,` + over + `,"tasks":[` + strings.Replace(one, `,"table":0`, "", 1) + `,` + two + `],` + tables + `}`, false},
		{"a table that is not there", `{"ok":true,` + over + `,"tasks":[` + strings.Replace(one, `"table":0`, `"table":1`, 1) + `,` + two + `],` + tables + `}`, false},
		{"a table before the first", `{"ok":true,` + over + `,"tasks":[` + strings.Replace(one, `"table":0`, `"table":-1`, 1) + `,` + two + `],` + tables + `}`, false},
		{"no state", `{"ok":true,` + over + `,"tasks":[` + strings.Replace(one, `"state":"S",`, "", 1) + `,` + two + `],` + tables + `}`, false},
		{"the answer of one task", `{"ok":true,"uids":[1,1,1,1],"gids":[1,1,1,1],"nnp":false,"cgroup":"/c","mountinfo":"row"}`, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := startFake(t, func(map[string]any) fakeReply { return ok(tc.reply) })
			conn, err := Dial(ctx5(t), f.path)
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = conn.Close() }()
			seen, err := conn.Views(ctx5(t), []procfacts.Task{{Pid: 5, Ino: 50}, {Pid: 6, Ino: 60}}, []string{"/a", "/b"})
			if !tc.ok {
				if seen != nil || !errors.Is(err, ErrProtocol) {
					t.Fatalf("got %+v, %v", seen, err)
				}
				return
			}
			if err != nil || len(seen) != 2 || seen[0].Mountinfo != "row\n" || seen[0].Tgid != 5 || seen[0].Cgroup != "/c" || seen[0].Gone || !seen[1].Gone {
				t.Fatalf("got %+v, %v", seen, err)
			}
			request := <-f.seen
			if asked, _ := json.Marshal(request["tasks"]); string(asked) != "[[5,50],[6,60]]" || request["op"] != "facts" {
				t.Fatalf("asked %v", request)
			}
		})
	}
}
