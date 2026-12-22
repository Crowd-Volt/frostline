package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/cli/local"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	lifecycleverbs "frostline/service/verbs/lifecycle"
)

// frameSteps is a recorder that leaves one frame, and ends well or is cut off.
type frameSteps struct {
	t    *testing.T
	fail error
	size int
	none bool // it fails before it records anything
}

func (s *frameSteps) Start(ctx context.Context, as ports.RunAs, in *ports.RecordIn) (ports.StopAnswer, error) {
	return s.Run(ctx, as, in)
}

func (s *frameSteps) Run(_ context.Context, _ ports.RunAs, in *ports.RecordIn) (ports.StopAnswer, error) {
	if !s.none {
		wrote(s.t, in.Work, s.size, false)
	}
	return ports.StopAnswer{"ok": []byte("true"), "kept": []byte("1")}, s.fail
}

// takeBox is the core with the real custody, verb and socket, and a recorder that only writes a frame.
type takeBox struct {
	*box
	steps *frameSteps
	verb  *lifecycleverbs.Record
	store *blobStore
}

func newTakeBox(t *testing.T) *takeBox {
	t.Helper()
	b := &takeBox{steps: &frameSteps{t: t, size: 40_000}}
	handler := func(ctx context.Context, c *service.Request) (service.Reply, error) { return b.verb.Handle(ctx, c) }
	b.box = newBoxPark(t, time.Second, map[string]service.Handler{"record": handler}, nil,
		func(ctx context.Context, p principal.Principal, size int64, src *os.File) (string, error) {
			return b.store.parkArtifact(ctx, p.Account, p.UID, size, src)
		}, func(p principal.Principal, shas []string) { b.store.releaseParked(p.UID, shas) },
		func(cfg *service.Config, state string) {
			bridge := cfg.Legacy.(*legacyBridge) //nolint:forcetypeassert // newBoxPark's own
			b.store = newBlobStore(state, &bridge.archives)
			bridge.blobs = b.store
			boot, err := recordBootID()
			must(t, err)
			owners := bridge.owners.(*sqlite.Store) //nolint:forcetypeassert // newBoxPark's own
			for _, device := range []string{"dev", "other"} {
				doc, docErr := json.Marshal(map[string]any{"id": "session-" + device, "state": "ready", "boot_id": boot, "supervisor_pid": os.Getpid()})
				must(t, docErr)
				seedSession(t, owners, device, doc)
			}
			alive := func() service.Judge {
				return service.Judge{Now: time.Now(), BootID: boot, Runs: func(int, uint64) bool { return true }}
			}
			b.verb = &lifecycleverbs.Record{Steps: b.steps, Folders: hostfacts.Recordings{}, Takes: recordTakes{bridge}, Sessions: &lifecycleverbs.Session{Store: owners, State: state},
				Reads: lifecycleverbs.Reads{Judge: alive, Now: time.Now}}
		})
	return b
}

// takes are the recordings the box holds.
func (b *takeBox) takes(t *testing.T) (dirs []string) {
	t.Helper()
	entries, err := os.ReadDir(filepath.Join(b.state, "core-io"))
	must(t, err)
	for _, entry := range entries {
		if strings.Contains(entry.Name(), "take-") {
			dirs = append(dirs, filepath.Join(b.state, "core-io", entry.Name()))
		}
	}
	return dirs
}

// told is what the caller of a record call was left with.
type told struct {
	call           *wire.Call
	next, out, err string
	code           int
	written        bool
}

// front makes a record call as the CLI does (cmd/frostline callCore): the output published by its transfer, the box told once it is.
// sink, when set, stands for a front that loses the artifact.
func (b *takeBox) front(t *testing.T, device string, words map[string]any, sink local.ArtifactSink) *told {
	t.Helper()
	raw, err := json.Marshal(words)
	must(t, err)
	args := schema.RawArgs{}
	must(t, json.Unmarshal(raw, &args))
	transfer, err := callerio.Prepare(t.Context(), catalog().Parser("record"), args, t.TempDir(), false)
	must(t, err)
	defer transfer.Close()
	raw, err = json.Marshal(args)
	must(t, err)
	said := &told{call: &wire.Call{V: wire.Version, ID: "c1", Verb: "record", Args: raw, Device: wire.DeviceID(device), Reply: wire.ReplyText, Output: wire.OutputJSON, Cwd: "/"}}
	var receipt callerio.Receipt
	var stdout, stderr bytes.Buffer
	client := local.Client{Socket: b.sock}
	exit, _ := client.Call(t.Context(), said.call, nil, local.Streams{Stdout: &stdout, Stderr: &stderr, Event: receipt.Event}, nil,
		func(ctx context.Context, frame wire.Artifact, file *os.File) error {
			if sink != nil {
				return sink(ctx, frame, file)
			}
			publishErr := transfer.Artifact(ctx, frame, file)
			said.written = publishErr == nil
			return publishErr
		})
	said.next = receipt.Settle(said.call, said.written, "", func(word *wire.Call) {
		_, wordErr := client.Call(t.Context(), word, nil, local.Streams{Stdout: io.Discard, Stderr: io.Discard}, nil, nil)
		must(t, wordErr)
	})
	said.code, said.out, said.err = exit.Code, stdout.String(), stderr.String()
	return said
}

// A foreground recording that arrived leaves nothing on the box, so its folder can be recorded into again, as often as one likes.
func TestAForegroundTakeThatArrivedLeavesTheBox(t *testing.T) {
	b := newTakeBox(t)
	dir := filepath.Join(t.TempDir(), "take")
	for i := range 3 {
		said := b.front(t, "dev", map[string]any{"out": dir, "seconds": 1}, nil)
		if said.code != 0 || !said.written || !there(filepath.Join(dir, "frames", "000000.png")) || said.next != "" {
			t.Fatalf("take %d: %+v", i, said)
		}
		if left := b.takes(t); len(left) != 0 {
			t.Fatalf("take %d is still on the box: %v", i, left)
		}
	}
}

// A foreground recording its caller did not get is the only copy: it stays, the caller is told how to get it, the name is not recorded
// over, and the stop that returns it frees the name.
func TestAForegroundTakeThatDidNotArriveStays(t *testing.T) {
	blocked := errors.New("the caller has no room")
	for name, tc := range map[string]struct {
		sink  local.ArtifactSink
		block bool
		size  int
	}{
		"the caller was killed before it read a byte":    {func(context.Context, wire.Artifact, *os.File) error { return blocked }, false, 40_000},
		"the caller read it and could not write it down": {nil, true, 3 << 20},
		"the caller read it all and died before it wrote": {func(_ context.Context, _ wire.Artifact, f *os.File) error {
			_, _ = io.Copy(io.Discard, f)
			return blocked
		}, false, 3 << 20},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel() // each waits out the stop of a take without a summary
			b := newTakeBox(t)
			b.steps.size = tc.size
			dir := filepath.Join(t.TempDir(), "my take")
			if tc.block {
				must(t, os.MkdirAll(dir, 0o700))
				must(t, os.WriteFile(filepath.Join(dir, "frames"), nil, 0o600)) // a file where the take has a folder; a full disk ends the same way
			}
			said := b.front(t, "dev", map[string]any{"out": dir, "seconds": 1}, tc.sink)
			back := "frostline record --stop '" + dir + "' --device dev"
			if said.written || !strings.HasPrefix(said.next, back+"   (") {
				t.Fatalf("the caller is told %q", said.next)
			}
			if left := b.takes(t); len(left) != 1 {
				t.Fatalf("the only copy is gone: %v", left)
			}
			for _, device := range []string{"dev", "other"} { // the name is the caller's folder, whatever the device
				again := b.front(t, device, map[string]any{"out": dir, "seconds": 1}, nil)
				if again.code == 0 || !strings.Contains(again.out, back+"   (returns it and frees the name") || len(b.takes(t)) != 1 {
					t.Fatalf("a repeat on %s: exit %d %s", device, again.code, again.out)
				}
			}
			if tc.block {
				must(t, os.Remove(filepath.Join(dir, "frames")))
			}
			got := b.front(t, "dev", map[string]any{"out": dir, "stop": true}, nil)
			info, err := os.Stat(filepath.Join(dir, "frames", "000000.png"))
			if err != nil || info.Size() != int64(tc.size) || got.code != 0 || !got.written {
				t.Fatalf("the stop returned %+v: %v", got, err)
			}
			if left := b.takes(t); len(left) != 0 {
				t.Fatalf("collected and confirmed, and still on the box: %v", left)
			}
			if said = b.front(t, "dev", map[string]any{"out": dir, "seconds": 1}, nil); said.code != 0 {
				t.Fatalf("the name is not free again: %+v", said)
			}
		})
	}
}

// A remote front is told of an output that it fetches after the call. When it never does, the take stays; its box may drop the blob.
func TestAForegroundTakeARemoteCallerNeverFetchedStays(t *testing.T) {
	b := newTakeBox(t)
	b.steps.size = 5 << 20
	remote := call("record", "dev", `{"out":"/laptop/take","seconds":1}`, nil)
	remote.Origin = wire.OriginServe
	conn := dial(t, b.sock)
	must(t, conn.Send(remote))
	var instance, parked string
	for done := false; !done; {
		frame, _, err := conn.Recv()
		must(t, err)
		switch f := frame.(type) {
		case wire.Event:
			var said struct{ Instance string }
			must(t, json.Unmarshal(f.Data, &said))
			instance = said.Instance
		case wire.Artifact:
			parked = f.Out
		case wire.Exit:
			done = true
		default:
		}
	}
	if left := b.takes(t); parked == "" || instance == "" || len(left) != 1 {
		t.Fatalf("parked %q, named %q, on the box %v", parked, instance, left)
	}
	word := call("record", "dev", `{"out":"/laptop/take","received":"`+instance+`"}`, nil)
	word.Origin = wire.OriginServe
	if said := roundTrip(t, b.sock, word); said.exit == nil || said.exit.Code != 0 || len(b.takes(t)) != 0 {
		t.Fatalf("fetched and confirmed: %+v, on the box %v", said, b.takes(t))
	}
}

// Only the take's own account lets go of it, by the take's own name, and only of a take that was handed over to a call that waited.
func TestAWrongWordLetsNothingGo(t *testing.T) {
	b := newTakeBox(t)
	lost := func(context.Context, wire.Artifact, *os.File) error { return errors.New("lost") }
	dir := filepath.Join(t.TempDir(), "take")
	b.front(t, "dev", map[string]any{"out": dir, "seconds": 1}, lost)
	uid, name := me(t)
	owner := principal.Principal{UID: uid, Account: name}
	instance := b.instance(t)
	say := func(p principal.Principal, device, out, word string) (int, string) {
		raw, err := json.Marshal(map[string]string{"out": out, "received": word})
		must(t, err)
		args, err := service.SchemaDecoder(catalog(), "record")(raw)
		must(t, err)
		var stdout, stderr bytes.Buffer
		reply, err := b.verb.Handle(t.Context(), &service.Request{Caller: service.Caller{Principal: p}, Verb: "record", Device: wire.DeviceID(device),
			Args: args, Output: wire.OutputJSON, Stdout: &stdout, Stderr: &stderr})
		must(t, err)
		return reply.Code, stdout.String()
	}
	for name, tc := range map[string]struct {
		device, dir, word string
		who               principal.Principal
	}{
		"another account":                {"dev", dir, instance, principal.Principal{UID: uid + 1, Account: "peer"}},
		"another account of the same id": {"dev", dir, instance, principal.Principal{UID: uid, Account: "peer"}},
		"another take's name":            {"dev", dir, "not-" + instance, owner},
		"no name":                        {"dev", dir, "", owner},
		"another device":                 {"other", dir, instance, owner},
		"another folder":                 {"dev", dir + "2", instance, owner},
	} {
		if code, out := say(tc.who, tc.device, tc.dir, tc.word); code == 0 || !strings.Contains(out, "no recording at") || len(b.takes(t)) != 1 {
			t.Errorf("%s: exit %d %s, on the box %v", name, code, out, b.takes(t))
		}
	}
	if code, out := say(owner, "dev", dir, instance); code != 0 || len(b.takes(t)) != 0 {
		t.Fatalf("the caller's own word: exit %d %s", code, out)
	}
	if code, _ := say(owner, "dev", dir, instance); code == 0 {
		t.Fatal("a repeated word found a take")
	}
	b.front(t, "dev", map[string]any{"out": dir, "background": true}, lost) // a background take is its device's, whoever collected it
	b.front(t, "dev", map[string]any{"out": dir, "stop": true}, nil)
	if code, _ := say(owner, "dev", dir, b.instance(t)); code == 0 || len(b.takes(t)) != 1 {
		t.Fatalf("a background take went at a word: exit %d", code)
	}
}

// instance is the name of the one recording on the box.
func (b *takeBox) instance(t *testing.T) string {
	t.Helper()
	held := b.takes(t)
	if len(held) != 1 {
		t.Fatalf("one recording is on the box, not %v", held)
	}
	raw, err := os.ReadFile(filepath.Join(held[0], "identity.json"))
	must(t, err)
	var identity takeIdentity
	must(t, json.Unmarshal(raw, &identity))
	return identity.Instance
}

// A recorder that was cut off with frames on the disk leaves them to the caller; one that recorded nothing leaves no take behind.
func TestAForegroundTakeThatWasCutOff(t *testing.T) {
	b := newTakeBox(t)
	b.steps.fail = errors.New("signal: killed")
	dir := filepath.Join(t.TempDir(), "take")
	if said := b.front(t, "dev", map[string]any{"out": dir, "seconds": 1}, nil); said.code == 0 || !there(filepath.Join(dir, "frames", "000000.png")) || len(b.takes(t)) != 0 {
		t.Fatalf("the frames it got: %+v, on the box %v", said, b.takes(t))
	}
	b.steps.none = true
	if said := b.front(t, "dev", map[string]any{"out": dir, "seconds": 1}, nil); said.code == 0 || said.written || len(b.takes(t)) != 0 {
		t.Fatalf("nothing was recorded: %+v, on the box %v", said, b.takes(t))
	}
}
