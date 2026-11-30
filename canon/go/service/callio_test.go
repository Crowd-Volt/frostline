package service

import (
	"os"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/cli/argparse"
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
	slot := wire.FDSpec{Name: "path", Kind: wire.FDInFile}
	pushSource := wire.FDSpec{Name: "source", Kind: wire.FDInFile}
	pushApp := wire.FDSpec{Name: "app", Kind: wire.FDInFile}
	for _, tc := range []struct {
		verb    string
		impl    Impl
		files   []*os.File
		specs   []wire.FDSpec
		allowed bool
	}{
		{"multitouch", ImplLegacy, []*os.File{input}, []wire.FDSpec{slot}, true},
		{"multitouch", ImplLegacy, []*os.File{pipe}, []wire.FDSpec{slot}, false},
		{"multitouch", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "other", Kind: wire.FDInFile}}, false},
		{"multitouch", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "path", Kind: wire.FDInDir}}, false},
		{"multitouch", ImplLegacy, nil, nil, false},
		{"multitouch", ImplGo, []*os.File{input}, []wire.FDSpec{slot}, true},
		{"multitouch", ImplGo, []*os.File{pipe}, []wire.FDSpec{slot}, false},
		{"multitouch", ImplGo, nil, nil, false},
		{"add", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}, true},
		{"add", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDInFile}}, true},
		{"add", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "other", Kind: wire.FDInFile}}, false},
		{"add", ImplLegacy, []*os.File{pipe}, []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}, false},
		{"add", ImplLegacy, nil, nil, false},
		{"test", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}}, true},
		{"test", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}, false},
		{"test", ImplLegacy, []*os.File{pipe}, []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}}, false},
		{"test", ImplLegacy, nil, nil, false},
		{"flow", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "file", Kind: wire.FDInFile}}, true},
		{"flow", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "env-file", Kind: wire.FDEnvFile}}, false},
		{"flow", ImplLegacy, []*os.File{pipe}, []wire.FDSpec{{Name: "file", Kind: wire.FDInFile}}, false},
		{"flow", ImplLegacy, nil, nil, false},
		{"push-file", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDInFile}}, true},
		{"push-file", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}, true},
		{"push-file", ImplLegacy, []*os.File{writable}, []wire.FDSpec{{Name: "source", Kind: wire.FDInFile}}, false},
		{"push-file", ImplLegacy, []*os.File{pipe}, []wire.FDSpec{{Name: "source", Kind: wire.FDInFile}}, false},
		{"push-file", ImplLegacy, nil, nil, false},
		{"push-file", ImplLegacy, []*os.File{input, input}, []wire.FDSpec{pushSource, pushApp}, true},
		{"push-file", ImplLegacy, []*os.File{input, input}, []wire.FDSpec{pushSource, slot}, false},
		{"push-file", ImplLegacy, []*os.File{input, input}, []wire.FDSpec{pushSource, {Name: "app", Kind: wire.FDInDir}}, false},
		{"push-file", ImplLegacy, []*os.File{input}, []wire.FDSpec{{Name: "source", Kind: wire.FDEnvFile}}, false},
		{"push-file", ImplLegacy, []*os.File{pipe}, []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}, false},
		{"push-file", ImplLegacy, []*os.File{input, writable}, []wire.FDSpec{pushSource, pushApp}, false},
		{"push-file", ImplLegacy, []*os.File{input, pipe}, []wire.FDSpec{pushSource, pushApp}, false},
		{"push-file", ImplLegacy, []*os.File{input, input}, []wire.FDSpec{pushApp, pushSource}, false},
		{"push-file", ImplLegacy, []*os.File{input, input, input}, []wire.FDSpec{pushSource, pushApp, pushApp}, false},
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
		{"devices", ImplLegacy, []*os.File{input}, []wire.FDSpec{slot}, false},
		// the capture verbs: the take or export folder a caller names arrives as one tar, or no folder at all
		{"motion", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "dir", Kind: wire.FDInDir}}, true},
		{"motion", ImplGo, nil, nil, true},
		{"motion", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "dir", Kind: wire.FDInFile}}, false},
		{"motion", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "mux", Kind: wire.FDInDir}}, false},
		{"motion", ImplGo, []*os.File{pipe}, []wire.FDSpec{{Name: "dir", Kind: wire.FDInDir}}, false},
		{"motion", ImplGo, []*os.File{input, input}, []wire.FDSpec{{Name: "dir", Kind: wire.FDInDir}, {Name: "dir", Kind: wire.FDInDir}}, false},
		{"audio", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "mux", Kind: wire.FDInDir}}, true},
		{"audio", ImplGo, nil, nil, true},
		{"audio", ImplGo, []*os.File{input}, []wire.FDSpec{{Name: "dir", Kind: wire.FDInDir}}, false},
		{"audio", ImplGo, []*os.File{pipe}, []wire.FDSpec{{Name: "mux", Kind: wire.FDInDir}}, false},
	} {
		err := checkLegacyInput(&Verb{Name: tc.verb, Impl: tc.impl}, tc.specs, tc.files)
		if tc.allowed != (err == nil) {
			t.Errorf("verb %s, slots %v, allowed %v: %v", tc.verb, tc.specs, tc.allowed, err)
		}
	}
}

func TestResidentFlowPlanUsesRealFrontDefaults(t *testing.T) {
	cat := catalog(t)
	decode := SchemaDecoders(cat)["flow"]
	base := []string{"flow", "--dry-run", "/caller/étapes.yaml"}
	for _, test := range []struct {
		argv    []string
		allowed bool
	}{
		{base, true},
		{[]string{"flow", "/caller/étapes.yaml"}, false},
		{[]string{"flow", "--dry-run", "relative.yaml"}, false},
		{[]string{"flow", "--dry-run", "/caller/../étapes.yaml"}, false},
		{[]string{"flow", "--dry-run", "/caller/étapes.json"}, false},
		{append(append([]string{}, base...), "--env-file=/host"), false},
		{append(append([]string{}, base...), "--output=/host"), false},
		{append(append([]string{}, base...), "--app=/host.app"), false},
		{append(append([]string{}, base...), "--env=A=--solo"), false},
		{append(append([]string{}, base...), "--deadline=30"), true},
		{append(append([]string{}, base...), "--deadline=31"), false},
		{append(append([]string{}, base...), "--deadline=0"), false},
	} {
		parsed, err := argparse.Parse(cat, test.argv, argparse.Options{})
		if err != nil {
			t.Fatal(err)
		}
		raw, err := schema.EncodeArgs(parsed.Verb, parsed.Args)
		if err != nil {
			t.Fatal(err)
		}
		if _, decodeErr := decode(raw); (decodeErr == nil) != test.allowed {
			t.Errorf("%v: allowed=%t error=%v", test.argv, test.allowed, decodeErr)
		}
	}
}

func TestFlowPlanRefusesNonPlanFields(t *testing.T) {
	decode := SchemaDecoders(catalog(t))["flow"]
	for _, raw := range []string{
		`{"file":"/valid.yml","dry_run":false}`,
		`{"file":"/invalid\u0000.yml","dry_run":true}`,
		`{"file":"/valid.yml","dry_run":true,"secrets":"secret"}`,
		`{"file":"/valid.yml","dry_run":true,"live":true}`,
		`{"file":"/valid.yml","dry_run":true,"no_fixtures":true}`,
		`{"file":"/valid.yml","dry_run":true,"strict":true}`,
		`{"file":"/valid.yml","dry_run":true,"observe":true}`,
		`{"file":"/valid.yml","dry_run":true,"variant":"preview"}`,
		`{"file":"/valid.yml","dry_run":true,"status_bar_time":"12:34"}`,
		`{"file":"/valid.yml","dry_run":true,"failure_as":"fixture"}`,
		`{"file":"/valid.yml","dry_run":true,"failure_copy":"/fixture"}`,
	} {
		if _, err := decode([]byte(raw)); err == nil {
			t.Errorf("accepted non-plan call %s", raw)
		}
	}
}

func TestDeferredRecordDecoderAdmitsOnlyAuditedModes(t *testing.T) {
	cat := catalog(t)
	decode := SchemaDecoders(cat)["record"]
	if decode == nil {
		t.Fatal("deferred record must be registered")
	}
	for _, raw := range []string{
		`{"out":"/caller/take","background":true,"seconds":2,"max_mb":32}`,
		`{"out":"/caller/take","status":true}`,
		`{"out":"/caller/take","stop":true}`,
	} {
		if _, err := decode([]byte(raw)); err != nil {
			t.Errorf("refused %s: %v", raw, err)
		}
	}
	for _, raw := range []string{
		`{"out":"/caller/take"}`,
		`{"out":"/caller/take","background":true,"stop":true}`,
		`{"out":"/caller/take","background":true,"video":true}`,
		`{"out":"/caller/take","background":true,"native":true}`,
		`{"out":"/caller/take","background":true,"owner":"2:3"}`,
		`{"out":"/caller/take","background":true,"max_mb":3841}`,
		`{"out":"/caller/take","background":true,"max_mb":0}`,
		`{"out":"/caller/take","stop":true,"seconds":2}`,
	} {
		if _, err := decode([]byte(raw)); err == nil {
			t.Errorf("accepted unsupported deferred record %s", raw)
		}
	}

	for _, flag := range []string{"--background", "--stop", "--status"} {
		parsed, err := argparse.Parse(cat, []string{"record", flag, "/caller/take"}, argparse.Options{})
		if err != nil {
			t.Fatal(err)
		}
		raw, err := schema.EncodeArgs(parsed.Verb, parsed.Args)
		if err != nil {
			t.Fatal(err)
		}
		if _, decodeErr := decode(raw); decodeErr != nil {
			t.Errorf("real argv for %s rejected: %v", flag, decodeErr)
		}
	}
}

func TestResidentPushFileRequiresCanonicalSourceAndApp(t *testing.T) {
	if status, _ := schema.CoreRoute("push-file"); status != schema.RouteCore {
		t.Fatalf("push-file route status = %q, want core", status)
	}
	decode := SchemaDecoders(catalog(t))["push-file"]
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
	if _, ok := TypedArguments(args).(*schema.TestHeadlessArgs); !ok {
		t.Fatalf("typed %T", TypedArguments(args))
	}
	if got := strings.Join(args.Argv(), " "); got != "--headless --only=A/b --up=settings --json /p/Demo.xctest" {
		t.Fatalf("argv %q", got)
	}
	args, err = decode([]byte(`{"target":"/p/Demo.xctestrun","minutes":5,"list":true}`))
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := TypedArguments(args).(*schema.TestArgs); !ok {
		t.Fatalf("typed %T", TypedArguments(args))
	}
	for _, raw := range []string{`{"headless":true,"target":"/p","minutes":5}`, `{"target":"/p","only":["A"]}`, `{"headless":true,"target":"/p","evidence_dir":"/e"}`} {
		if _, err := decode([]byte(raw)); err == nil {
			t.Errorf("accepted %s", raw)
		}
	}
}
