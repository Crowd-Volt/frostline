package observeverbs

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"io"
	"os"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/service"
)

// saveFlow is one `test save` on the run r-live, whose record of calls is calls: its answer, and the file it handed over.
func saveFlow(t *testing.T, calls string, args string, output wire.OutputMode) (answer, file string) {
	t.Helper()
	world := reportWorld()
	at := world.World["runs/r-live/agent-calls.jsonl"]
	at.Data = base64.StdEncoding.EncodeToString([]byte(calls))
	world.World["runs/r-live/agent-calls.jsonl"] = at
	cat, err := reportCatalog()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := service.SchemaDecoder(&cat, "test")([]byte(args))
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	call := &service.Request{Verb: "test", Args: decoded, Stdout: &out, Stderr: io.Discard, Reply: wire.ReplyText, Output: output, Commit: func() error { return nil },
		Artifact: func(a wire.Artifact, f *os.File) error {
			data, err := io.ReadAll(f)
			if a.Name != "out" || a.Kind != wire.ArtifactFile {
				t.Errorf("artifact %+v", a)
			}
			file = string(data)
			return err
		}}
	clock := Clock{Now: func() time.Time { return time.Unix(1_700_000_000, 0) }}
	if _, err := (&Verbs{Logs: openWorld(world), Clock: clock}).TestSave(t.Context(), call); err != nil {
		t.Fatal(err)
	}
	return out.String(), file
}

const savedCalls = `{"t":1,"argv":["up","Hello"],"result":{"ok":true}}
{"t":2,"argv":["tap","Start"],"result":{"ok":true,"label":"Start","tap":[1,2]}}
{"t":3,"argv":["type","--secret"],"result":{"ok":true}}
`

func TestARunIsSavedAsAFlow(t *testing.T) {
	t.Parallel()
	const name = `{"action":"save","out":"login.yaml"}`
	answer, file := saveFlow(t, savedCalls, name, wire.OutputJSON)
	var said struct {
		Out   string   `json:"out"`
		Next  string   `json:"next"`
		Flow  string   `json:"flow"`
		Needs []string `json:"needs"`
		Steps int      `json:"steps"`
	}
	if err := json.Unmarshal([]byte(answer), &said); err != nil {
		t.Fatalf("%q: %v", answer, err)
	}
	if want := "---\n- launchApp\n- tapOn: \"Start\"\n- inputText: \"${PASSWORD}\"\n"; !strings.Contains(file, want) {
		t.Errorf("the file is\n%s", file)
	}
	if said.Out != "login.yaml" || said.Steps != 3 || said.Flow != "" || len(said.Needs) != 1 || !strings.Contains(said.Next, "test flow login.yaml") {
		t.Errorf("answered %s", answer)
	}
	if words, _ := saveFlow(t, savedCalls, name, wire.OutputHuman); !strings.Contains(words, "Saved 3 steps to login.yaml\n") || !strings.Contains(words, "PASSWORD") {
		t.Errorf("in words: %s", words)
	}
}

func TestAFlowIsShownWithoutAFile(t *testing.T) {
	t.Parallel()
	words, file := saveFlow(t, savedCalls, `{"action":"save"}`, wire.OutputHuman)
	if file != "" || !strings.HasPrefix(words, "# Saved by") || !strings.Contains(words, "\n- tapOn: \"Start\"\n") {
		t.Errorf("file %q, words %s", file, words)
	}
	answer, _ := saveFlow(t, savedCalls, `{"action":"save"}`, wire.OutputJSON)
	if !strings.Contains(answer, `"flow":"# Saved by`) {
		t.Errorf("answered %s", answer)
	}
}

func TestNothingDoneIsNothingToSave(t *testing.T) {
	t.Parallel()
	if answer, _ := saveFlow(t, strings.SplitAfter(savedCalls, "\n")[0], `{"action":"save"}`, wire.OutputJSON); !strings.Contains(answer, `"error":"not-found"`) {
		t.Errorf("answered %s", answer)
	}
}

// The end of a record that is longer than what is read begins in the middle of a line: that part is no call, and no fault either.
func TestALongRecordIsReadFromItsEnd(t *testing.T) {
	t.Parallel()
	long := strings.Repeat(`{"t":1,"argv":["look"],"result":{"ok":true,"pad":"`+strings.Repeat("x", 4000)+`"}}`+"\n", recordMost/4000+1)
	answer, _ := saveFlow(t, long+savedCalls, `{"action":"save"}`, wire.OutputJSON)
	if strings.Contains(answer, "could not be read") || !strings.Contains(answer, `"steps":3`) {
		t.Errorf("answered %.600s", answer)
	}
}
