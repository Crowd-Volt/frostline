package main

import (
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"sync"
	"syscall"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/cli/argparse"
	"frostline/cli/callerio"
	"frostline/schema"
	"frostline/service"
)

// pushFileBox is a core whose `device push` handler keeps the payload file it was handed; every other verb answers ok.
func pushFileBox(t *testing.T) (string, func() (string, bool)) {
	t.Helper()
	var (
		mu     sync.Mutex
		got    string
		handed bool
	)
	sock, _, _ := walkBox(t, stubbed(productionNatives(t), func(_ context.Context, req *service.Request) (service.Reply, error) {
		if req.Verb == "device push" && req.InputFile != nil && req.InputKind == wire.FDInFile {
			raw, err := io.ReadAll(io.LimitReader(req.InputFile, 1<<12))
			mu.Lock()
			got, handed = string(raw), err == nil
			mu.Unlock()
		}
		return service.Reply{Started: true, Result: json.RawMessage(`{"ok":true}`)}, nil
	}))
	return sock, func() (string, bool) {
		mu.Lock()
		defer mu.Unlock()
		return got, handed
	}
}

// The documented `frostline device push APP payload.json`: the front opens the file and sends it in the payload slot, and the
// server admits that slot and hands the file to the verb.
func TestAPushPayloadFileGoesThroughTheFrontAndTheServer(t *testing.T) {
	t.Parallel()
	sock, handed := pushFileBox(t)
	path := fixtureFile(t, "payload-*.json", `{"aps":{"alert":"hi"}}`)
	cat := catalog()
	line := []string{"device", "push", "org.example.toy", path}
	parsed, err := argparse.Parse(cat, line, argparse.Options{})
	must(t, err)
	transfer, err := callerio.Prepare(t.Context(), cat.Parser(parsed.Verb), parsed.Args, t.TempDir(), true)
	if err != nil || transfer == nil {
		t.Fatalf("the front: %v", err)
	}
	t.Cleanup(transfer.Close)
	raw, err := schema.EncodeArgs(parsed.Verb, parsed.Args)
	must(t, err)
	c := call(cat.RouteVerb(line), "d1", string(raw), nil)
	c.FDs = transfer.Specs
	w := dial(t, sock)
	must(t, w.Send(c, transfer.Files...))
	r := collect(t, w)
	if r.exit == nil || r.exit.Code != 0 || r.exit.Error != nil {
		t.Fatalf("the payload file was refused: exit %+v, out %q, err %q", r.exit, r.out, r.errText)
	}
	if got, ok := handed(); !ok || got != `{"aps":{"alert":"hi"}}` {
		t.Fatalf("the verb got %q (%v)", got, ok)
	}
}

// The payload slot takes only a regular file opened read-only: a FIFO (whose read could block the verb past the call's end) and
// a file open for writing are refused before the verb runs, as every other input file is.
func TestAPushPayloadSlotRefusesWhatIsNotAReadOnlyFile(t *testing.T) {
	t.Parallel()
	sock, handed := pushFileBox(t)
	fifo := filepath.Join(t.TempDir(), "payload")
	must(t, syscall.Mkfifo(fifo, 0o600))
	reader, err := os.OpenFile(fifo, os.O_RDONLY|syscall.O_NONBLOCK, 0) //nolint:gosec // a FIFO of this test
	must(t, err)
	t.Cleanup(func() { _ = reader.Close() })
	writable, err := os.OpenFile(fixtureFile(t, "payload-*.json", `{"aps":{}}`), os.O_RDWR, 0)
	must(t, err)
	t.Cleanup(func() { _ = writable.Close() })
	for name, file := range map[string]*os.File{"a FIFO": reader, "a file open for writing": writable} {
		c := call("device push", "d1", `{"bundle":"org.example.toy","payload":"/caller/payload.json"}`, nil)
		c.FDs = []wire.FDSpec{{Name: "payload", Kind: wire.FDInFile}}
		w := dial(t, sock)
		must(t, w.SetReadDeadline(time.Now().Add(5*time.Second)))
		must(t, w.Send(c, file))
		if r := collect(t, w); r.exit == nil || r.exit.Code == 0 {
			t.Errorf("%s was admitted: exit %+v, out %q", name, r.exit, r.out)
		}
	}
	if got, ok := handed(); ok {
		t.Fatalf("the verb ran with %q", got)
	}
}
