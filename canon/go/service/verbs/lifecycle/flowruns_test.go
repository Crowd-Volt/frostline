package lifecycleverbs

import (
	"archive/tar"
	"bytes"
	"context"
	"encoding/json"
	"io"
	"os"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/private"
	"frostline/service"
)

const parityFlow = `appId: dev.frostline.parity.lab
---
- launchApp
- assertVisible: "Choose a fixture to load."
- takeScreenshot: start
- tapOn: "Success"
- assertVisible: "Trail running shoes"
- takeScreenshot: success
- tapOn: "Trail running shoes"
`

// memRuns is ports.FlowRunStore in memory.
type memRuns struct {
	docs, trees map[ports.FlowRunID][]byte
	err         error
}

func (m *memRuns) PutFlowRun(_ context.Context, id ports.FlowRunID, doc, tree []byte) error {
	if m.err != nil {
		return m.err
	}
	if m.docs == nil {
		m.docs, m.trees = map[ports.FlowRunID][]byte{}, map[ports.FlowRunID][]byte{}
	}
	m.docs[id], m.trees[id] = doc, tree
	return nil
}

func (m *memRuns) FlowRun(_ context.Context, id ports.FlowRunID) (doc, tree []byte, found bool, err error) {
	doc, found = m.docs[id]
	return doc, m.trees[id], found, nil
}

// flowTar is a flow folder as the front sends it: states.yaml (parityFlow) and a file beside it.
func flowTar(t *testing.T) []byte { t.Helper(); return tarOfFlow(t, parityFlow) }

func tarOfFlow(t *testing.T, text string) []byte {
	t.Helper()
	var buf bytes.Buffer
	w := tar.NewWriter(&buf)
	for name, body := range map[string]string{"states.yaml": text, "sub/other.yaml": "appId: x\n---\n- launchApp\n"} {
		if err := w.WriteHeader(&tar.Header{Name: name, Mode: 0o600, Size: int64(len(body)), Typeflag: tar.TypeReg}); err != nil {
			t.Fatal(err)
		}
		if _, err := io.WriteString(w, body); err != nil {
			t.Fatal(err)
		}
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	return buf.Bytes()
}

// tarFile is one file of a tar ("" when it holds none).
func tarFile(t *testing.T, tree []byte, name string) string {
	t.Helper()
	r := tar.NewReader(bytes.NewReader(tree))
	for {
		head, err := r.Next()
		if err != nil {
			return ""
		}
		if head.Name == name {
			body, _ := io.ReadAll(r)
			return string(body)
		}
	}
}

// engineAnswers is a fake engine that prints its JSON answer, as the Python flow does.
type engineAnswers struct {
	answer string
	fakeFlows
}

func (e *engineAnswers) Run(ctx context.Context, s *ports.FlowStep) (ports.FlowRan, error) {
	ran, err := e.fakeFlows.Run(ctx, s)
	_, _ = io.WriteString(s.Stdout, e.answer)
	return ran, err
}

func keptFlowCall(t *testing.T, kept ports.FlowRunStore, engine *engineAnswers, raw string, edit func(*service.Request)) (service.Reply, string, error) {
	t.Helper()
	return keptFlowOf(t, kept, engine, raw, nil, edit)
}

// keptFlowOf is keptFlowCall with a reader of the device's record.
func keptFlowOf(t *testing.T, kept ports.FlowRunStore, engine *engineAnswers, raw string, record func(context.Context, string) ([]byte, bool, error),
	edit func(*service.Request)) (service.Reply, string, error) {
	t.Helper()
	input, err := os.CreateTemp(t.TempDir(), "flow-*.tar")
	if err != nil {
		t.Fatal(err)
	}
	if _, err = input.Write(flowTar(t)); err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	c := &service.Request{Caller: service.Caller{Principal: principal.Principal{Account: "mia", UID: 1001}}, Args: flowArgs(t, raw),
		InputFile: input, InputKind: wire.FDInDir, Stdout: &out, Stderr: io.Discard, Output: wire.OutputJSON, Device: "mia-1"}
	if edit != nil {
		edit(c)
	}
	flow := &Flow{Runs: engine, Kept: kept, Record: record, Now: func() time.Time { return time.Unix(1_800_000_000, 0) },
		Budget: Budget{Reserve: func(context.Context, string, uint32, int64, int) (uint64, error) { return 1, nil }, Release: func(uint64) {}}}
	reply, err := flow.Handle(t.Context(), c)
	return reply, out.String(), err
}

const flowFile = `{"file":"/home/mia/f/states.yaml","flow_root":"/home/mia/f"`

// Every flow run is kept with the states its flow declares, and its answer names it: up --state RUN:STATE starts from it.
func TestAFlowRunIsKeptAndItsAnswerNamesIt(t *testing.T) {
	kept := &memRuns{}
	engine := &engineAnswers{fakeFlows: fakeFlows{ran: ports.FlowRan{Started: true, Code: 11}}, answer: `{"ok": false, "error": "flow-failed"}` + "\n"}
	reply, out, err := keptFlowCall(t, kept, engine, flowFile+`}`, func(c *service.Request) { c.RunOwnerOnly, c.Session = true, "s-1" })
	if err != nil || reply.Code != 11 {
		t.Fatalf("reply %+v err %v", reply, err)
	}
	var answer struct {
		Error   string `json:"error"`
		FlowRun struct {
			ID     string `json:"id"`
			States []struct {
				ID   string `json:"id"`
				Step int    `json:"step"`
			} `json:"states"`
			Steps int `json:"steps"`
		} `json:"flow_run"`
	}
	if json.Unmarshal([]byte(out), &answer) != nil || answer.Error != "flow-failed" || len(answer.FlowRun.ID) != 12 || answer.FlowRun.Steps != 7 ||
		len(answer.FlowRun.States) != 2 || answer.FlowRun.States[1].ID != "success" || answer.FlowRun.States[1].Step != 6 {
		t.Fatalf("answer %s", out)
	}
	doc := kept.docs[ports.FlowRunID(answer.FlowRun.ID)]
	var run flowRun
	if json.Unmarshal(doc, &run) != nil || run.By != "s-1" || run.File != "/home/mia/f/states.yaml" || run.Root != "/home/mia/f" {
		t.Fatalf("kept %s", doc)
	}
	if tarFile(t, kept.trees[run.ID], "states.yaml") != parityFlow {
		t.Fatal("the kept folder is not the one sent")
	}
}

// A flow run on a private device is not kept, with its key too: up --state starts from a kept run for every call of the account.
func TestAFlowRunOnAPrivateDeviceIsNotKept(t *testing.T) {
	book := private.Open(t.TempDir())
	if _, err := book.Give("mine", testKey, time.Now()); err != nil {
		t.Fatal(err)
	}
	for device, want := range map[string]int{"mine": 0, "yours": 1} {
		kept := &memRuns{}
		engine := &engineAnswers{fakeFlows: fakeFlows{ran: ports.FlowRan{Started: true}}, answer: `{"ok": true}` + "\n"}
		_, out, err := keptFlowCall(t, kept, engine, flowFile+`}`, func(c *service.Request) {
			c.Device = wire.DeviceID(device)
			c.SetKey(book, testKey)
		})
		if err != nil || len(kept.docs) != want || strings.Contains(out, "flow_run") != (want == 1) {
			t.Errorf("%s: kept %d, want %d: %s %v", device, len(kept.docs), want, out, err)
		}
	}
}

// --until runs only the steps up to the state: the core cuts the flow it hands the engine, which never sees the word.
func TestUntilCutsTheFlowTheEngineRuns(t *testing.T) {
	kept := &memRuns{}
	engine := &engineAnswers{fakeFlows: fakeFlows{ran: ports.FlowRan{Started: true}}, answer: `{"ok": true}` + "\n"}
	_, out, err := keptFlowCall(t, kept, engine, flowFile+`,"until":"start"}`, nil)
	if err != nil {
		t.Fatal(err)
	}
	ran := tarFile(t, []byte(engine.tree), "states.yaml")
	if !strings.HasSuffix(ran, "- takeScreenshot: start\n") || strings.Contains(ran, "Success") || tarFile(t, []byte(engine.tree), "sub/other.yaml") == "" {
		t.Fatalf("the engine ran:\n%s", ran)
	}
	if slices.ContainsFunc(engine.got.Args, func(w string) bool { return strings.HasPrefix(w, "--until") || w == "start" }) {
		t.Fatalf("the engine was told --until: %q", engine.got.Args)
	}
	var answer struct {
		FlowRun struct{ ID string } `json:"flow_run"`
	}
	if json.Unmarshal([]byte(out), &answer) != nil || tarFile(t, kept.trees[ports.FlowRunID(answer.FlowRun.ID)], "states.yaml") != parityFlow {
		t.Fatalf("the kept run is not the whole flow: %s", out)
	}
	if _, _, err = keptFlowCall(t, kept, engine, flowFile+`,"until":"5"}`, nil); err != nil || !strings.HasSuffix(tarFile(t, []byte(engine.tree), "states.yaml"), "- assertVisible: \"Trail running shoes\"\n") {
		t.Fatalf("until a step number: %v\n%s", err, engine.tree)
	}
}

func TestUntilNamesTheStatesWhenItNamesNone(t *testing.T) {
	engine := &engineAnswers{fakeFlows: fakeFlows{ran: ports.FlowRan{Started: true}}}
	for until, want := range map[string]string{"nope": "states: start, success; steps: 1 to 7", "8": "steps: 1 to 7"} {
		_, _, err := keptFlowCall(t, nil, engine, flowFile+`,"until":"`+until+`"}`, nil)
		if err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%s: %v", until, err)
		}
	}
	if _, _, err := keptFlowCall(t, nil, engine, flowFile+`,"until":"start","dry_run":true}`, nil); err == nil || !strings.Contains(err.Error(), "--dry-run") {
		t.Errorf("until with dry run: %v", err)
	}
	if engine.got != nil {
		t.Fatal("the engine ran")
	}
}

// A run the engine never started, or one the store refused, is not named; nor is any run on a core that keeps none.
func TestOnlyAStartedKeptRunIsNamed(t *testing.T) {
	for name, tc := range map[string]struct {
		kept    ports.FlowRunStore
		started bool
	}{"not started": {&memRuns{}, false}, "store refused": {&memRuns{err: io.ErrShortWrite}, true}, "no store": {nil, true}} {
		engine := &engineAnswers{fakeFlows: fakeFlows{ran: ports.FlowRan{Started: tc.started}}, answer: `{"ok": true}` + "\n"}
		_, out, _ := keptFlowCall(t, tc.kept, engine, flowFile+`}`, nil)
		if out != `{"ok": true}`+"\n" {
			t.Errorf("%s: %q", name, out)
		}
	}
	engine := &engineAnswers{fakeFlows: fakeFlows{ran: ports.FlowRan{Started: true}}, answer: "Flow passed\n"}
	_, out, _ := keptFlowCall(t, &memRuns{}, engine, flowFile+`}`, func(c *service.Request) { c.Output = wire.OutputHuman })
	if !strings.HasPrefix(out, "Flow passed\n  Run         ") || !strings.Contains(out, "(states: start, success)") {
		t.Errorf("human: %q", out)
	}
}
