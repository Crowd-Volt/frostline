package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// fakeFlows records the step it was asked to run and answers as told.
type fakeFlows struct {
	err   error
	got   *ports.FlowStep
	stdin string
	tree  string
	ran   ports.FlowRan
}

func (f *fakeFlows) Run(_ context.Context, s *ports.FlowStep) (ports.FlowRan, error) {
	f.got = s
	if s.Stdin != nil {
		body, _ := io.ReadAll(s.Stdin)
		f.stdin = string(body)
	}
	var tree bytes.Buffer
	_, _ = s.Tree(&tree, 1<<20)
	f.tree = tree.String()
	return f.ran, f.err
}

type flowHarness struct {
	reserveEr error
	runs      *fakeFlows
	released  []uint64
	reserved  []int64
	artifacts []wire.Artifact
}

func (h *flowHarness) call(t *testing.T, raw string, edit func(*service.Request)) (reply service.Reply, out string, err error) {
	t.Helper()
	input, createErr := os.CreateTemp(t.TempDir(), "flow-*.tar")
	if createErr != nil {
		t.Fatal(createErr)
	}
	if _, err = input.WriteString("tar bytes"); err != nil {
		t.Fatal(err)
	}
	var output bytes.Buffer
	c := &service.Request{
		Caller:    service.Caller{Principal: principal.Principal{Account: "mia", UID: 1001}},
		Args:      flowArgs(t, raw),
		InputFile: input,
		InputKind: wire.FDInDir,
		Stdout:    &output,
		Stderr:    &output,
		Output:    wire.OutputJSON,
		Device:    "mia-1",
		Artifact: func(a wire.Artifact, f *os.File) error {
			if f == nil {
				t.Errorf("artifact %q has no descriptor", a.Name)
			}
			h.artifacts = append(h.artifacts, a)
			return nil
		},
	}
	if edit != nil {
		edit(c)
	}
	flow := &Flow{Runs: h.runs, Budget: Budget{
		Reserve: func(_ context.Context, _ string, _ uint32, size int64, _ int) (uint64, error) {
			h.reserved = append(h.reserved, size)
			return uint64(len(h.reserved)), h.reserveEr
		},
		Release: func(hold uint64) { h.released = append(h.released, hold) }}}
	reply, err = flow.Handle(t.Context(), c)
	return reply, output.String(), err
}

func flowArgs(t *testing.T, raw string) service.Args {
	t.Helper()
	return addArgs0(t, "test", `{"action":"flow",`+strings.TrimPrefix(raw, "{"))
}

func TestFlowRunsTheEngineForTheCallerAndPassesItsExitStatus(t *testing.T) {
	h := &flowHarness{runs: &fakeFlows{ran: ports.FlowRan{Code: 11, Started: true}}}
	reply, _, err := h.call(t, `{"file":"/home/mia/f/login.yaml","flow_root":"/home/mia/f","strict":true}`, func(c *service.Request) {
		c.FlowEnv = map[string]string{"PASS": "p\"w", "A": "1"}
		c.RunOwnerOnly = true
		c.TTY = wire.TTY{Stdout: true, Cols: 90}
	})
	if err != nil || reply.Code != 11 || !reply.Started {
		t.Fatalf("reply %+v err %v", reply, err)
	}
	got := h.runs.got
	if got.Device != "mia-1" || !got.RunOwnerOnly || got.Cols != 90 || got.Output != "json" || got.WantOutput || got.WantPicture {
		t.Errorf("step %+v", got)
	}
	if slices.Index(got.Args, "flow") != 0 || slices.Index(got.Args, "--env-file=-") != 1 || !slices.Contains(got.Args, "/home/mia/f/login.yaml") || !slices.Contains(got.Args, "--strict") {
		t.Errorf("args %q", got.Args)
	}
	if want := "A=\"1\"\nPASS=\"p\"w\"\n"; h.runs.stdin != want {
		t.Errorf("environment on stdin %q, want %q", h.runs.stdin, want)
	}
	for _, word := range got.Args {
		if strings.Contains(word, "p\"w") {
			t.Errorf("a secret value reached the engine's command line: %q", got.Args)
		}
	}
	if h.runs.tree != "tar bytes" {
		t.Errorf("the engine was not given the caller's folder: %q", h.runs.tree)
	}
	if len(h.reserved) != 1 || len(h.released) != 1 || h.released[0] != 1 {
		t.Errorf("room reserved %v, released %v", h.reserved, h.released)
	}
}

func TestFlowHandsBackTheOutputFolderAndThePicture(t *testing.T) {
	out, pic := tempFile(t, "tar"), tempFile(t, "png")
	h := &flowHarness{runs: &fakeFlows{ran: ports.FlowRan{Code: 11, Started: true, Output: out, OutputSize: 3, Picture: pic, PictureSize: 3}}}
	reply, _, err := h.call(t, `{"file":"/f/x.yaml","flow_root":"/f","output":"/f/out","failure_as":"/f/flow-failure.png"}`, nil)
	if err != nil || reply.Code != 11 {
		t.Fatalf("reply %+v err %v", reply, err)
	}
	if !h.runs.got.WantOutput || !h.runs.got.WantPicture {
		t.Errorf("step %+v", h.runs.got)
	}
	want := []wire.Artifact{{Name: "output", Kind: wire.ArtifactDir, Size: 3}, {Name: "failure_as", Kind: wire.ArtifactFile, Size: 3}}
	if !slices.Equal(h.artifacts, want) {
		t.Errorf("artifacts %+v, want %+v", h.artifacts, want)
	}
}

func TestFlowAnswersWhatItCouldNotDo(t *testing.T) {
	notStarted := &flowHarness{runs: &fakeFlows{err: errors.New("no room")}}
	reply, out, err := notStarted.call(t, `{"file":"/f/x.yaml","flow_root":"/f"}`, nil)
	// canary-r22: the reason went to stderr only, and the answer said "test ended with exit 22 and no answer".
	if err != nil || reply.Code != 22 || reply.Started || reply.Err == nil || reply.Err.Effect != wire.EffectNone ||
		reply.Err.Message != "could not start the command: the host's part failed" ||
		!strings.Contains(string(reply.Err.Data), `"hint":"nothing ran: try again`) || !strings.Contains(string(reply.Err.Data), service.InCoreLog) {
		t.Errorf("not started: %+v %v %q", reply, err, out)
	}
	refused := &flowHarness{runs: &fakeFlows{err: ports.ErrFlowNotCommitted}}
	reply, _, _ = refused.call(t, `{"file":"/f/x.yaml","flow_root":"/f"}`, nil)
	if reply.Code != principal.RefusedExit || reply.Err == nil || reply.Err.Code != wire.CodeDenied || reply.Started {
		t.Errorf("not committed: %+v", reply)
	}
	cut := &flowHarness{runs: &fakeFlows{ran: ports.FlowRan{Started: true}, err: errors.New("pipe closed")}}
	reply, _, _ = cut.call(t, `{"file":"/f/x.yaml","flow_root":"/f"}`, nil)
	if reply.Code != 22 || !reply.Started || reply.Err == nil || reply.Err.Effect != wire.EffectUnknown {
		t.Errorf("cut off: %+v", reply)
	}
	noRoom := &flowHarness{runs: &fakeFlows{}, reserveEr: errors.New("busy")}
	if _, _, err = noRoom.call(t, `{"file":"/f/x.yaml","flow_root":"/f"}`, nil); err == nil || noRoom.runs.got != nil {
		t.Errorf("a call with no room ran: %v", err)
	}
}

func TestFlowRefusesWhatItWillNotRun(t *testing.T) {
	for name, tc := range map[string]struct {
		raw  string
		edit func(*service.Request)
		want string
	}{
		"a json flow":        {raw: `{"file":"/f/x.json","flow_root":"/f"}`, want: ".yaml or .yml"},
		"a relative path":    {raw: `{"file":"x.yaml","flow_root":"/f"}`, want: "absolute"},
		"an unclean path":    {raw: `{"file":"/f/../x.yaml","flow_root":"/f"}`, want: "absolute"},
		"no root":            {raw: `{"file":"/f/x.yaml"}`, want: "absolute"},
		"a file outside":     {raw: `{"file":"/other/x.yaml","flow_root":"/f"}`, want: "not inside"},
		"a sibling prefix":   {raw: `{"file":"/foo/x.yaml","flow_root":"/f"}`, want: "not inside"},
		"secrets":            {raw: `{"file":"/f/x.yaml","flow_root":"/f","secrets":"/s.json"}`, want: "--secrets"},
		"raw env":            {raw: `{"file":"/f/x.yaml","flow_root":"/f","env":["TOKEN=abc"]}`, want: "typed secret field"},
		"a path to read":     {raw: `{"file":"/f/x.yaml","flow_root":"/f","env_file":["/home/mia/.env"]}`, want: "typed secret field"},
		"an app folder":      {raw: `{"file":"/f/x.yaml","flow_root":"/f","app":"/home/mia/X.app"}`, edit: func(c *service.Request) { c.InputApp = tempFile(t, "app") }, want: "added app"},
		"a file, not folder": {raw: `{"file":"/f/x.yaml","flow_root":"/f"}`, edit: func(c *service.Request) { c.InputKind = wire.FDInFile }, want: "its folder"},
		"no folder":          {raw: `{"file":"/f/x.yaml","flow_root":"/f"}`, edit: func(c *service.Request) { c.InputFile = nil }, want: "its folder"},
	} {
		t.Run(name, func(t *testing.T) {
			h := &flowHarness{runs: &fakeFlows{}}
			_, _, err := h.call(t, tc.raw, tc.edit)
			var refused *service.Failure
			if !errors.As(err, &refused) || refused.Code != wire.CodeUsage || !strings.Contains(refused.Message, tc.want) {
				t.Fatalf("error %v, want a usage refusal naming %q", err, tc.want)
			}
			if h.runs.got != nil || len(h.reserved) != 0 {
				t.Errorf("the engine ran or room was held for a refused call")
			}
		})
	}
}

func tempFile(t *testing.T, content string) *os.File {
	t.Helper()
	file, err := os.CreateTemp(t.TempDir(), "x-*")
	if err != nil {
		t.Fatal(err)
	}
	if _, err = file.WriteString(content); err != nil {
		t.Fatal(err)
	}
	if _, err = file.Seek(0, io.SeekStart); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	return file
}

func addArgs0(t *testing.T, verb, raw string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)[verb](json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

// A flow that launches an added app (--app NAME) keeps it as an up does: the app is stamped before the engine runs, so an add never
// removes an app that only flow suites launch as unused. A flow with no --app stamps nothing.
func TestAFlowWithAnAddedAppStampsItBeforeTheEngineRuns(t *testing.T) {
	stamps := &seen{}
	store := &fakeStore{existing: map[string]lifecycle.InstalledApp{"Demo": {}}}
	h := &flowHarness{runs: &fakeFlows{ran: ports.FlowRan{Code: 0, Started: true}}}
	for _, tc := range []struct {
		raw  string
		want []string
	}{
		{`{"file":"/home/mia/f/login.yaml","flow_root":"/home/mia/f","app":"Demo"}`, []string{"Demo"}},
		{`{"file":"/home/mia/f/login.yaml","flow_root":"/home/mia/f"}`, nil},
	} {
		stamps.launched = nil
		input := tempFile(t, "tar bytes")
		test := &Test{Flow: &Flow{Runs: h.runs, Budget: Budget{
			Reserve: func(context.Context, string, uint32, int64, int) (uint64, error) { return 1, nil },
			Release: func(uint64) {}}}, Store: store, Reads: Reads{AppSeen: stamps, Now: unusedNow}}
		var out bytes.Buffer
		c := &service.Request{Caller: service.Caller{Principal: principal.Principal{Account: "mia", UID: 1001}},
			Args: flowArgs(t, tc.raw), InputFile: input, InputKind: wire.FDInDir, Stdout: &out, Stderr: &out, Output: wire.OutputJSON}
		if _, err := test.Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		if got := slices.Sorted(maps.Keys(stamps.launched)); !slices.Equal(got, tc.want) || len(got) > 0 && !stamps.launched["Demo"].Equal(unusedNow()) {
			t.Fatalf("%s: stamped %v", tc.raw, stamps.launched)
		}
	}
}

// Without --app the engine may start the one app that has the flow's appId: that app is stamped too, and the engine is told whose apps
// it may look at, whatever the caller's environment says.
func TestAFlowWithoutAnAppStampsTheOneItsAppIDNames(t *testing.T) {
	stamps := &seen{}
	filed := lifecycle.App{Shared: true, Clock: &lifecycle.AppClock{Filed: unusedNow()}}
	mine, other := filed, filed
	mineID, otherID := "com.example.mine", "com.example.other"
	mine.Name, mine.BundleID, other.Name, other.BundleID = "Demo", &mineID, "Other", &otherID
	runs := &fakeFlows{ran: ports.FlowRan{Code: 0, Started: true}}
	input := tempFile(t, string(tarOfFlow(t, "appId: com.example.mine\n---\n- launchApp\n")))
	test := &Test{Flow: &Flow{Runs: runs, Kept: &memRuns{}, Budget: Budget{
		Reserve: func(context.Context, string, uint32, int64, int) (uint64, error) { return 1, nil },
		Release: func(uint64) {}}}, Store: &fakeStore{existing: map[string]lifecycle.InstalledApp{"Demo": {}, "Other": {}}},
		Reads: Reads{AppSeen: stamps, Now: unusedNow, Apps: func() ([]lifecycle.App, error) { return []lifecycle.App{mine, other}, nil }}}
	c := &service.Request{Caller: service.Caller{Principal: principal.Principal{Account: "mia", UID: 1001}}, Env: map[string]string{flowAccount: "eve"},
		Args: flowArgs(t, `{"file":"/home/mia/f/states.yaml","flow_root":"/home/mia/f"}`), InputFile: input, InputKind: wire.FDInDir,
		Stdout: io.Discard, Stderr: io.Discard, Output: wire.OutputJSON}
	if _, err := test.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if got := slices.Sorted(maps.Keys(stamps.launched)); !slices.Equal(got, []string{"Demo"}) || runs.got.Env[flowAccount] != "mia" {
		t.Fatalf("stamped %v, for %q", got, runs.got.Env[flowAccount])
	}
	if c.Env[flowAccount] != "eve" {
		t.Fatal("the call's own environment was changed")
	}
}

// A flow's failure names what failed, never the call's private run folder (its full detail is the core's log's), and the box's own
// refusal is answered in its words with the administrator's step.
func TestFlowAnswersNameNoPrivateFolder(t *testing.T) {
	const private = "/home/mia/.local/state/frostline/core-io/archive-123"
	leak := func(what string) error {
		return &ports.PrivateError{What: what, Err: errors.New("open " + private + "/failure.png: too many levels of symbolic links")}
	}
	host := &ports.PrivateError{What: "the flow's folder could not be made", Err: fmt.Errorf("make %s: %w", private, &ports.HostRefusal{Message: hostWords})}
	for name, tc := range map[string]struct { //nolint:govet // a test table
		ran          ports.FlowRan
		err          error
		message      string
		hint, stderr string
		send         error
	}{
		"not started": {err: leak("the flow's folder could not be made"),
			message: "could not start the command: the flow's folder could not be made", hint: "nothing ran: try again"},
		"the box's refusal": {err: host, message: "could not start the command: " + hostWords, hint: hostHint},
		"cut off":           {ran: ports.FlowRan{Started: true}, err: leak("the flow's output could not be taken"), message: "the command's output was cut off: the flow's output could not be taken", hint: service.InCoreLog},
		"a failed flow's evidence": {ran: ports.FlowRan{Started: true, Code: 1}, err: leak("the failure picture could not be taken"),
			stderr: "frostline: the flow's output could not be handed over: the failure picture could not be taken"},
		"the transfer": {ran: ports.FlowRan{Started: true, Picture: pictureFile(t), PictureSize: 3}, send: errors.New("write " + private + "/failure.png: broken pipe"),
			message: "the flow ran but its output could not be handed over: the transfer failed", hint: service.InCoreLog},
	} {
		t.Run(name, func(t *testing.T) {
			h := &flowHarness{runs: &fakeFlows{ran: tc.ran, err: tc.err}}
			reply, out, err := h.call(t, `{"file":"/f/x.yaml","flow_root":"/f","failure_as":"/f/fail.png"}`, func(c *service.Request) {
				if tc.send != nil {
					c.Artifact = func(wire.Artifact, *os.File) error { return tc.send }
				}
			})
			said := out
			if reply.Err != nil {
				said += reply.Err.Message + string(reply.Err.Data)
			}
			if err != nil || strings.Contains(said, private) || strings.Contains(said, "core-io") {
				t.Fatalf("the answer names the private folder: %v %q", err, said)
			}
			if tc.message != "" && (reply.Err == nil || reply.Err.Message != tc.message || !strings.Contains(string(reply.Err.Data), `"hint":"`+tc.hint)) {
				t.Fatalf("answer %+v, want %q hint %q", reply.Err, tc.message, tc.hint)
			}
			if !strings.Contains(out, tc.stderr) {
				t.Fatalf("stderr %q, want %q", out, tc.stderr)
			}
		})
	}
}

func pictureFile(t *testing.T) *os.File {
	t.Helper()
	name := filepath.Join(t.TempDir(), "failure.png")
	if err := os.WriteFile(name, []byte("png"), 0o600); err != nil {
		t.Fatal(err)
	}
	file, err := os.Open(name) //nolint:gosec // the test's own file
	if err != nil {
		t.Fatal(err)
	}
	return file
}
