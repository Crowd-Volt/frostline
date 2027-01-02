package service

import (
	"os"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/schema"
)

func TestLegacyInputRequiresTheGestureSlotAndARegularReadOnlyDescriptor(t *testing.T) {
	path := t.TempDir() + "/gesture.json"
	if err := os.WriteFile(path, []byte("{}"), 0o600); err != nil {
		t.Fatal(err)
	}
	input, err := os.Open(path) //nolint:gosec // test fixture
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = input.Close() }()
	writable, err := os.OpenFile(path, os.O_RDWR, 0) //nolint:gosec // test fixture
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = writable.Close() }()
	pipe, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = pipe.Close() }()
	defer func() { _ = writer.Close() }()
	slot := wire.FDSpec{Name: "values-0", Kind: wire.FDInFile}
	pushSource := wire.FDSpec{Name: "source", Kind: wire.FDInFile}
	pushApp := wire.FDSpec{Name: "app", Kind: wire.FDInFile}
	for _, tc := range []struct {
		verb    string
		impl    Impl
		files   []*os.File
		specs   []wire.FDSpec
		allowed bool
	}{
		{"gesture", ImplLegacy, []*os.File{input}, []wire.FDSpec{slot}, true},
		{"gesture", ImplLegacy, []*os.File{pipe}, []wire.FDSpec{slot}, false},
		{"gesture", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "other", Kind: wire.FDInFile}}, false},
		{"gesture", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "values-0", Kind: wire.FDInDir}}, false},
		{"gesture", ImplLegacy, nil, nil, true}, // pinch and drag take no file
		{"gesture", ImplGo, []*os.File{input}, []wire.FDSpec{slot}, true},
		{"gesture", ImplGo, []*os.File{pipe}, []wire.FDSpec{slot}, false},
		{"gesture", ImplGo, nil, nil, true},
		{"device push", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "payload", Kind: wire.FDInFile}}, true},
		{"device push", ImplGo, []*os.File{pipe}, []wire.FDSpec{{Name: "payload", Kind: wire.FDInFile}}, false},
		{"device push", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "payload", Kind: wire.FDInDir}}, false},
		{"device push", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "other", Kind: wire.FDInFile}}, false},
		{"device push", ImplGo, nil, nil, true}, // stdin and --payload-text send no file
		{"app add", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}, true},
		{"app add", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDInFile}}, true},
		{"app add", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "other", Kind: wire.FDInFile}}, false},
		{"app add", ImplLegacy, []*os.File{pipe}, []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}, false},
		{"app add", ImplLegacy, nil, nil, false},
		{"test", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}}, true},
		{"test", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}, false},
		{"test", ImplLegacy, []*os.File{pipe}, []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}}, false},
		{"test", ImplLegacy, nil, nil, false},
		{"test save", ImplGo, nil, nil, true},
		{"test save", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}}, false},
		{"test flow", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "file", Kind: wire.FDInDir}}, true},
		{"test flow", ImplGo, []*os.File{input, input}, []wire.FDSpec{{Name: "file", Kind: wire.FDInDir}, {Name: "app", Kind: wire.FDInDir}}, true},
		{"test flow", ImplGo, []*os.File{input, input}, []wire.FDSpec{{Name: "file", Kind: wire.FDInDir}, {Name: "other", Kind: wire.FDInDir}}, false},
		{"test flow", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "file", Kind: wire.FDInFile}}, false},
		{"test flow", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "env-file", Kind: wire.FDEnvFile}}, false},
		{"test flow", ImplGo, []*os.File{pipe}, []wire.FDSpec{{Name: "file", Kind: wire.FDInDir}}, false},
		{"test flow", ImplGo, nil, nil, false},
		{"state push", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDInFile}}, true},
		{"state push", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}, true},
		{"state push", ImplLegacy, []*os.File{writable}, []wire.FDSpec{{Name: "source", Kind: wire.FDInFile}}, false},
		{"state push", ImplLegacy, []*os.File{pipe}, []wire.FDSpec{{Name: "source", Kind: wire.FDInFile}}, false},
		{"state push", ImplLegacy, nil, nil, false},
		{"state push", ImplLegacy, []*os.File{input, input}, []wire.FDSpec{pushSource, pushApp}, true},
		{"state push", ImplLegacy, []*os.File{input, input}, []wire.FDSpec{pushSource, slot}, false},
		{"state push", ImplLegacy, []*os.File{input, input}, []wire.FDSpec{pushSource, {Name: "app", Kind: wire.FDInDir}}, false},
		{"state push", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDEnvFile}}, false},
		{"state push", ImplLegacy, []*os.File{pipe}, []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}, false},
		{"state push", ImplLegacy, []*os.File{input, writable}, []wire.FDSpec{pushSource, pushApp}, false},
		{"state push", ImplLegacy, []*os.File{input, pipe}, []wire.FDSpec{pushSource, pushApp}, false},
		{"state push", ImplLegacy, []*os.File{input, input}, []wire.FDSpec{pushApp, pushSource}, false},
		{"state push", ImplLegacy, []*os.File{input, input, input}, []wire.FDSpec{pushSource, pushApp, pushApp}, false},
		// lab 5 r19: a member's uploaded app folder reached the Go `up` and was refused as an unknown slot
		{"up", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "app", Kind: wire.FDInDir}}, true},
		{"up", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}}, true},
		{"up", ImplGo, nil, nil, true},
		{"up", ImplGo, []*os.File{pipe}, []wire.FDSpec{{Name: "app", Kind: wire.FDInDir}}, false},
		{"up", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "app", Kind: wire.FDInFile}}, false},
		{"up", ImplGo, []*os.File{input, input}, []wire.FDSpec{{Name: "app", Kind: wire.FDInDir}, {Name: "target", Kind: wire.FDInDir}}, false},
		{"relaunch", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "app", Kind: wire.FDInDir}}, true},
		{"relaunch", ImplGo, nil, nil, true},
		{"relaunch", ImplGo, []*os.File{pipe}, []wire.FDSpec{{Name: "app", Kind: wire.FDInDir}}, false},
		// the test products as one tar, then a tar for each --same-path folder, in order
		{"test", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}}, true},
		{"test", ImplGo, []*os.File{input, input}, []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}, {Name: "same_path-0", Kind: wire.FDInDir}}, true},
		{"test", ImplGo, []*os.File{input, input, input}, []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}, {Name: "same_path-0", Kind: wire.FDInDir}, {Name: "same_path-1", Kind: wire.FDInDir}}, true},
		{"test", ImplGo, nil, nil, false},
		{"test", ImplGo, []*os.File{pipe}, []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}}, false},
		{"test", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "target", Kind: wire.FDInFile}}, false},
		{"test", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}, false},
		{"test", ImplGo, []*os.File{input, input}, []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}, {Name: "same_path-1", Kind: wire.FDInDir}}, false},
		{"test", ImplGo, []*os.File{input, input}, []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}, {Name: "xctestrun", Kind: wire.FDInFile}}, false},
		{"test", ImplGo, []*os.File{input, pipe}, []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}, {Name: "same_path-0", Kind: wire.FDInDir}}, false},
		// device spawn: a tar for each --same-path folder, in order, or none
		{"device spawn", ImplGo, nil, nil, true},
		{"device spawn", ImplGo, []*os.File{input, input}, []wire.FDSpec{{Name: "same_path-0", Kind: wire.FDInDir}, {Name: "same_path-1", Kind: wire.FDInDir}}, true},
		{"device spawn", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "same_path-1", Kind: wire.FDInDir}}, false},
		{"device spawn", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "same_path-0", Kind: wire.FDInFile}}, false},
		{"device spawn", ImplGo, []*os.File{pipe}, []wire.FDSpec{{Name: "same_path-0", Kind: wire.FDInDir}}, false},
		{"device spawn", ImplGo, nil, []wire.FDSpec{{Name: "same_path-0", Kind: wire.FDInDir}}, false},
		{"device list", ImplLegacy, []*os.File{input}, []wire.FDSpec{slot}, false},
		// the capture verbs: the take or export folder a caller names arrives as one tar, or no folder at all
	} {
		err := checkLegacyInput(&Verb{Name: tc.verb, Impl: tc.impl}, tc.specs, tc.files)
		if tc.allowed != (err == nil) {
			t.Errorf("verb %s, slots %v, allowed %v: %v", tc.verb, tc.specs, tc.allowed, err)
		}
	}
}

func TestResidentPushFileRequiresCanonicalSourceAndApp(t *testing.T) {
	if status, _ := schema.CoreRoute("state push"); status != schema.RoutePublic {
		t.Fatalf("state push route status = %q, want public", status)
	}
	decode := NativeDecoders(catalog(t))["state push"]
	if decode == nil {
		t.Fatal("file upload is not registered")
	}
	for _, raw := range []string{
		`{"app":"Demo Café","source":"/caller/é.bin","to":"files","dest":"Folder/" }`,
		`{"app":"/foreign/Demo.app","source":"/caller/file"}`,
		`{"app":"alice/Demo","source":"/caller/file"}`,
		`{"app":"Demo","source":"-"}`,
	} {
		if _, err := decode([]byte(raw)); err != nil {
			t.Fatal(err)
		}
	}
	for _, raw := range []string{
		`{"app":"Demo","source":"file"}`,
		`{"app":"Demo","source":"/caller/../file"}`,
		`{"app":"/foreign/Demo","source":"/caller/file"}`,
		`{"app":"/foreign/../Demo.app","source":"/caller/file"}`,
		`{"app":"~/Demo.app","source":"/caller/file"}`,
		`{"app":"De\u0000mo","source":"/caller/file"}`,
		`{"app":"/caller/.app","source":"/caller/file"}`,
		`{"app":"owner/nested/Demo","source":"/caller/file"}`,
		`{"app":"owner/..","source":"/caller/file"}`,
		`{"app":"owner/","source":"/caller/file"}`,
		`{"app":"Demo","source":"/"}`,
		`{"app":".Demo","source":"/caller/file"}`,
		`{"app":"","source":"/caller/file"}`,
		`{"app":"a\\b","source":"/caller/file"}`,
		`{"app":"Demo","source":"/caller/file","dest":".frostline-x/y"}`,
		`{"app":"Demo","source":"/caller/file","dest":"."}`,
		`{"app":"Demo","source":"/caller/file","dest":"../file"}`,
		`{"app":"Demo","source":"/caller/file","dest":"/file"}`,
		`{"app":"Demo","source":"/caller/file","dest":"d\u0000"}`,
		`{"app":"Demo","source":"/caller/file","to":"home"}`,
		`{"app":"Demo","source":"/caller/file","dest":"x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x/x"}`,
	} {
		if _, err := decode([]byte(raw)); err == nil {
			t.Errorf("accepted unsupported upload %s", raw)
		}
	}
}

func TestTestHeadlessHasItsOwnGrammarAndTheOthersDoNot(t *testing.T) {
	cat := catalog(t)
	decode := NativeDecoders(cat)["test"]
	args, err := decode([]byte(`{"headless":true,"target":"/p/Demo.xctest","only":["A/b"],"up":"settings","json":true}`))
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := TypedArguments(args).(*schema.TestXctestHeadlessArgs); !ok {
		t.Fatalf("typed %T", TypedArguments(args))
	}
	if got := strings.Join(args.Argv(), " "); got != "--headless --only=A/b --up=settings --json /p/Demo.xctest" {
		t.Fatalf("argv %q", got)
	}
	args, err = decode([]byte(`{"action":"xctest","target":"/p/Demo.xctestrun","minutes":5,"only":["A/b"],"list":true}`))
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := TypedArguments(args).(*schema.TestXctestArgs); !ok {
		t.Fatalf("typed %T", TypedArguments(args))
	}
	for _, raw := range []string{`{"headless":true,"target":"/p","minutes":5}`, `{"action":"xctest","target":"/p","up":"settings"}`, `{"headless":true,"target":"/p","evidence_dir":"/e"}`} {
		if _, err := decode([]byte(raw)); err == nil {
			t.Errorf("accepted %s", raw)
		}
	}
}

// A verb whose slots take a list of files hands its handler every one, not only the first (lab 8, 12-14: `device media add` of
// two files was refused "the files were not sent with the call").
func TestAVerbOfFileListsGetsEveryFile(t *testing.T) {
	t.Parallel()
	for verb, want := range map[string]bool{"test": true, "device spawn": true, "device media": true, "up": false, "state push": false, "gesture": false} {
		if got := takesInputList(verb, false); got != want {
			t.Errorf("%s: takesInputList %v, want %v", verb, got, want)
		}
	}
	if takesInputList("test", true) {
		t.Error("a flow call's tree is its only input")
	}
}
