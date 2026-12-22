//go:build linux

package main

import (
	"archive/tar"
	"bytes"
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"

	"frostline/adapters/appstore"
	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/principal"
	"frostline/schema"
	"frostline/service"
	lv "frostline/service/verbs/lifecycle"
)

// probeFolder is the tar a client makes of a small simulator app whose files take 2 MiB: from its size alone it could hold the
// 50,000 entries one archive may.
func probeFolder(t *testing.T) *os.File {
	t.Helper()
	const plist = `<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict><key>CFBundleIdentifier</key><string>dev.test.probe</string><key>CFBundleExecutable</key><string>Probe</string>
<key>CFBundleSupportedPlatforms</key><array><string>iPhoneSimulator</string></array></dict></plist>`
	var body bytes.Buffer
	w := tar.NewWriter(&body)
	for _, f := range []struct {
		name, body string
		mode       int64
	}{{"Info.plist", plist, 0o644}, {"Probe", "binary", 0o755}, {"assets.car", strings.Repeat("a", 2<<20), 0o644}} {
		must(t, w.WriteHeader(&tar.Header{Name: f.name, Typeflag: tar.TypeReg, Mode: f.mode, Size: int64(len(f.body))}))
		_, err := io.WriteString(w, f.body)
		must(t, err)
	}
	must(t, w.Close())
	path := filepath.Join(t.TempDir(), "in.tar")
	must(t, os.WriteFile(path, body.Bytes(), 0o600))
	file, err := os.Open(path) //nolint:gosec // the test's own file
	must(t, err)
	t.Cleanup(func() { _ = file.Close() })
	return file
}

// Many adds of one account run at once, on the real limits: each holds the files its own app has, not the most its size allows.
// Four held 200,064 of the account's 200,000 between them, so the fourth `up ./MyApp.app` started at once was refused.
func TestAddsOfOneAccountAtOnceHoldTheirOwnFilesOnly(t *testing.T) {
	t.Parallel()
	const calls = 8
	state := t.TempDir()
	book, err := sqlite.Open(t.Context(), filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	must(t, err)
	t.Cleanup(func() { _ = book.Close() })
	bridge := &legacyBridge{}
	bridge.archives.probe = func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}, 4096, nil
	}
	// Every add waits in its last step, its room still held, until each of the others is there too or has ended.
	var there sync.WaitGroup
	there.Add(calls)
	var most archiveUsage
	var once sync.Once
	add := &lv.Add{
		Store:  appstore.Store{State: state, Book: book},
		Budget: archiveReservation(bridge, state),
		Reads:  lv.Reads{Apps: func() ([]lifecycle.App, error) { return nil, nil }},
		Warm: func(context.Context, *service.Request, lv.WarmApp) (map[string]json.RawMessage, error) {
			there.Done()
			there.Wait()
			once.Do(func() {
				bridge.archives.mu.Lock()
				defer bridge.archives.mu.Unlock()
				most = bridge.archives.held
			})
			return map[string]json.RawMessage{}, nil
		},
	}
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decoder := service.NativeDecoders(&catalog)["app add"]
	replies := make([]string, calls)
	var ended sync.WaitGroup
	for i := range calls {
		args, err := decoder(json.RawMessage(`{"source":"/x/Probe.app","name":"probe` + strconv.Itoa(i) + `"}`))
		must(t, err)
		input := probeFolder(t)
		ended.Add(1)
		go func() {
			defer ended.Done()
			var out bytes.Buffer
			call := &service.Request{Caller: service.Caller{Principal: principal.Principal{Account: "alice", UID: 1000}}, Stdout: &out, Stderr: io.Discard,
				Output: wire.OutputJSON, Args: args, InputFile: input, InputKind: wire.FDInDir}
			reply, err := add.Handle(context.Background(), call)
			if err != nil || reply.Code != 0 {
				replies[i] = out.String() + " " + strconv.Itoa(reply.Code)
				there.Done() // refused: the others are not to wait for it
			}
		}()
	}
	ended.Wait()
	for i, refused := range replies {
		if refused != "" {
			t.Errorf("add %d of %d at once: %s", i, calls, refused)
		}
	}
	if most.inodes < calls*3 || most.inodes > calls*16 {
		t.Errorf("%d adds of three files each held %d files", calls, most.inodes)
	}
	if bridge.archives.held != (archiveUsage{}) || bridge.archives.book.Len() != 0 {
		t.Errorf("holds left: %+v", bridge.archives.held)
	}
}
