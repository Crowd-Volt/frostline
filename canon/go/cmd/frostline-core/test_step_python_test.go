package main

import (
	"context"
	"encoding/binary"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"frostline/adapters/pyruntime"
	"frostline/api/wire"
	"frostline/cli/argparse"
	"frostline/domain/principal"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
	lifecycleverbs "frostline/service/verbs/lifecycle"
)

// `test xctest` from the command line a caller types to the answer of the real Python `_test-step`: the front's parser,
// the core's decoder and verb, the real step adapter and the CLI's own parser. Only the staging of the caller's folder
// and the room for it are a test's. Every other test of the verb stubs the runner, so a command line the step could not
// parse passed them all (#1952).
func TestTheXCTestCommandLinesReachTheRealPythonStep(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	kit, err := filepath.Abs(filepath.Join("..", "..", "..", ".."))
	if err != nil {
		t.Fatal(err)
	}
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	run := func(t *testing.T, line ...string) (int, string, string) {
		t.Helper()
		own := t.TempDir()
		wrapper, state := filepath.Join(own, "frostline"), filepath.Join(own, "state")
		script := "#!/bin/sh\nexec python3 -B '" + filepath.Join(kit, "canon", "stack", "tools", "frostline.py") + "' \"$@\"\n"
		if err := os.WriteFile(wrapper, []byte(script), 0o700); err != nil { //nolint:gosec // the test's own script
			t.Fatal(err)
		}
		if mkErr := os.Mkdir(state, 0o700); mkErr != nil {
			t.Fatal(mkErr)
		}
		step := &pyruntime.Runner{Wrapper: wrapper, Home: kit, State: state, Account: "alice", UserHome: own, RuntimeDir: own}

		parsed, err := argparse.Parse(&cat, line, argparse.Options{})
		if err != nil {
			t.Fatalf("%q: %v", line, err)
		}
		raw, err := schema.EncodeArgs(parsed.Verb, parsed.Args)
		if err != nil {
			t.Fatalf("%q: %v", line, err)
		}
		args, err := service.NativeDecoders(&cat)["test"](raw)
		if err != nil {
			t.Fatalf("%q: %v", line, err)
		}
		made := filepath.Join(own, "products.tar")
		if writeErr := os.WriteFile(made, nil, 0o600); writeErr != nil {
			t.Fatal(writeErr)
		}
		input, err := os.Open(made) //nolint:gosec // the test's own file
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = input.Close() })
		var out, errOut strings.Builder
		verb := &lifecycleverbs.Test{Runner: pyruntime.Tester{CLI: step}, Extract: emptyBundleProducts,
			Work: &fake.Workspace{Dir: t.TempDir(), Device: filepath.Join(own, "device-io")}}
		verb.Judge = func() service.Judge { return service.Judge{Procfs: "/proc"} }
		reply, err := verb.Handle(t.Context(), &service.Request{
			Caller: service.Caller{Principal: principal.Principal{Account: "alice", UID: 1002}},
			Output: wire.OutputJSON, Stdout: &out, Stderr: &errOut, Args: args,
			InputFile: input, InputKind: wire.FDInDir, Device: "u1002-d1", Verb: "test",
		})
		if err != nil {
			t.Fatalf("%q: %v", line, err)
		}
		return reply.Code, out.String(), errOut.String()
	}
	// each answer is one only a parsed command line gets: a listing, the refusal of a box without Apple's XCTest files,
	// and the headless runner looking for its device (there is none in this state folder)
	for name, want := range map[string]struct {
		said, stderr string
		line         []string
		code         int
	}{
		"list":     {line: []string{"test", "xctest", "/p/Demo.xctestrun", "--list", "--json"}, said: `"target":"Demo"`},
		"run":      {line: []string{"test", "xctest", "/p/Demo.xctestrun", "--json"}, code: 2, said: "needs your Xcode's XCTest files"},
		"headless": {line: []string{"test", "xctest", "--headless", "/p/Demo.xctestrun", "--json"}, code: 125, stderr: "headless XCTest"},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			code, said, stderr := run(t, want.line...)
			if code != want.code || !strings.Contains(said, want.said) || !strings.Contains(stderr, want.stderr) {
				t.Errorf("%q: exit %d, want %d\nstdout %s\nstderr %s", want.line, code, want.code, said, stderr)
			}
		})
	}
}

// emptyBundleProducts lays out a products folder whose one test bundle is an arm64 Mach-O with no load commands.
func emptyBundleProducts(_ context.Context, copyIn func(io.Writer, int64) (int64, error), _ int64, dst string, _ func(int) error) error {
	if _, err := copyIn(io.Discard, 1<<20); err != nil {
		return err
	}
	plist := func(body string) []byte {
		return []byte(`<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict>` + body + `</dict></plist>`)
	}
	mach := make([]byte, 32)
	for i, word := range []uint32{0xfeedfacf, 0x0100000c, 0, 8} { // magic, arm64, subtype, bundle
		binary.LittleEndian.PutUint32(mach[4*i:], word)
	}
	if err := os.MkdirAll(filepath.Join(dst, "Demo.xctest"), 0o700); err != nil {
		return err
	}
	for name, data := range map[string][]byte{
		"Demo.xctestrun": plist(`<key>Demo</key><dict><key>BlueprintName</key><string>Demo</string>` +
			`<key>TestBundlePath</key><string>__TESTROOT__/Demo.xctest</string></dict>`),
		"Demo.xctest/Info.plist": plist(`<key>CFBundleExecutable</key><string>Demo</string>`),
		"Demo.xctest/Demo":       mach,
	} {
		if err := os.WriteFile(filepath.Join(dst, name), data, 0o600); err != nil {
			return err
		}
	}
	return nil
}
