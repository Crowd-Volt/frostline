package observeverbs

import (
	"archive/tar"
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

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// sent is what a call handed the caller as an artifact.
type sent struct {
	name string
	kind wire.ArtifactKind
	body []byte
}

type mediaCase struct {
	env     map[string]string
	device  string
	account string
	input   []byte
	owner   bool
}

// serve runs one verb through its registered handler over a world, as the service user unless the case names a member.
func (m *mediaCase) serve(t *testing.T, verbs *Verbs, verb, args string) (service.Reply, map[string]json.RawMessage, []sent) {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := service.SchemaDecoder(&cat, verb)([]byte(args))
	if err != nil {
		t.Fatalf("decode %s: %v", args, err)
	}
	var out bytes.Buffer
	var artifacts []sent
	call := &service.Request{
		Caller: service.Caller{Principal: principal.Principal{}, RunOwnerOnly: m.owner},
		Verb:   wire.VerbName(verb),
		Args:   decoded,
		Stdout: &out,
		Stderr: io.Discard,
		Reply:  wire.ReplyText,
		Output: wire.OutputJSON,
		Commit: func() error { return nil },
		Env:    m.env,
		Device: wire.DeviceID(m.device),
		Artifact: func(a wire.Artifact, f *os.File) error {
			body, rerr := io.ReadAll(f)
			artifacts = append(artifacts, sent{name: string(a.Name), kind: a.Kind, body: body})
			return rerr
		},
	}
	if m.account != "" {
		call.Principal = principal.Principal{Account: m.account, UID: 1001}
	}
	if m.input != nil {
		file, ferr := os.CreateTemp(t.TempDir(), "in-*.tar")
		if ferr != nil {
			t.Fatal(ferr)
		}
		if _, ferr = file.Write(m.input); ferr != nil {
			t.Fatal(ferr)
		}
		call.InputFile, call.InputKind = file, wire.FDInDir
	}
	reply, _ := verbs.handler(verb)(t.Context(), call)
	var body map[string]json.RawMessage
	if text := bytes.TrimSpace(out.Bytes()); len(text) > 0 {
		if err = json.Unmarshal(text, &body); err != nil {
			t.Fatalf("answer %q: %v", out.String(), err)
		}
	}
	return reply, body, artifacts
}

func mediaVerbs(w *oracleWorld, media ports.MediaOpener) *Verbs {
	clock := Clock{Now: func() time.Time { return time.Unix(0, int64(w.Now*1e9)) }}
	return &Verbs{Logs: &worldHost{w: w, alive: true, session: "ready"}, Clock: clock, Media: media}
}

func text(t *testing.T, raw json.RawMessage) string {
	t.Helper()
	var s string
	_ = json.Unmarshal(raw, &s)
	return s
}

// motionFixture is the export the analyzer's oracle test reads (cli/recordanalyze): one fixture for the stop and the reader.
func motionFixture(t *testing.T) string {
	t.Helper()
	return fixture(t, filepath.Join("..", "..", "..", "..", "cli", "recordanalyze", "testdata", "motion", "motion.jsonl"))
}

func fixture(t *testing.T, name string) string {
	t.Helper()
	body, err := os.ReadFile(filepath.Join("testdata", name)) //nolint:gosec // a fixture of this package
	if err != nil {
		t.Fatal(err)
	}
	return string(body)
}

func tarOf(t *testing.T, files map[string]string) []byte {
	t.Helper()
	var buf bytes.Buffer
	w := tar.NewWriter(&buf)
	for name, body := range files {
		if err := w.WriteHeader(&tar.Header{Name: name, Mode: 0o644, Size: int64(len(body)), Typeflag: tar.TypeReg}); err != nil {
			t.Fatal(err)
		}
		if _, err := w.Write([]byte(body)); err != nil {
			t.Fatal(err)
		}
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	return buf.Bytes()
}

func untar(t *testing.T, body []byte) map[string]string {
	t.Helper()
	out := map[string]string{}
	r := tar.NewReader(bytes.NewReader(body))
	for {
		h, err := r.Next()
		if err != nil {
			return out
		}
		data, _ := io.ReadAll(r)
		out[h.Name] = string(data)
	}
}

type fakeMedia struct {
	reply   string
	nodes   []ports.MediaNode
	removed []string
	sent    []string
	scale   int64
}

func (f *fakeMedia) TimeScale() int64 { return max(1, f.scale) }
func (f *fakeMedia) Close()           {}
func (f *fakeMedia) Command(_ context.Context, verb, argument string, _ time.Duration) (json.RawMessage, error) {
	f.sent = append(f.sent, verb+" "+argument)
	return json.RawMessage(f.reply), nil
}
func (f *fakeMedia) Nodes(context.Context) ([]ports.MediaNode, error) { return f.nodes, nil }
func (f *fakeMedia) Remove(_ context.Context, name string) error {
	f.removed = append(f.removed, name)
	return nil
}
func (f *fakeMedia) opener() ports.MediaOpener {
	return func(context.Context, model.DeviceID) (ports.Media, error) { return f, nil }
}

func TestMotionStartAnswersAndSaysWhenTheObserverCannot(t *testing.T) {
	t.Parallel()
	w := reviewWorld(nil)
	media := &fakeMedia{reply: `{"status":"ok","verb":"motion","on":true,"t_start":12.5,"n":3}`, scale: 4,
		nodes: []ports.MediaNode{{Label: "Go", Frame: []float64{0, 0, 10, 10}}}}
	m := &mediaCase{}
	_, got, _ := m.serve(t, mediaVerbs(w, media.opener()), "motion", `{"action":"start","layers":400,"frames":1800,"mb":16}`)
	if string(got["on"]) != "true" || string(got["t_start"]) != "12.5" || string(got["time_scale"]) != "4" ||
		text(t, got["next"]) != "do the interaction, then: frostline motion stop /tmp/motion" {
		t.Errorf("start: %v", got)
	}
	if len(media.sent) != 1 || media.sent[0] != "motion start layers=400 frames=1800 bytes=16777216" {
		t.Errorf("command %v", media.sent)
	}
	old := &fakeMedia{reply: `{"status":"unknown verb","verb":"x"}`}
	reply, got, _ := m.serve(t, mediaVerbs(w, old.opener()), "motion", `{"action":"start"}`)
	if text(t, got["error"]) != "unsupported" || !strings.Contains(text(t, got["next"]), "canon 4.36") || reply.Code != 12 {
		t.Errorf("old observer: %v (exit %d)", got, reply.Code)
	}
}

// stop merges the ring, keeps the labels and gives the caller the folder, which `record analyze` reads.
func TestMotionStopDeliversTheExport(t *testing.T) {
	t.Parallel()
	w := reviewWorld(map[string]string{"frames-live": "/", "frames-live/frostline-motion.jsonl": motionFixture(t)})
	media := &fakeMedia{reply: `{"status":"ok","verb":"motion","frames":240,"bytes":22429,"segments":1,"layers":4,"stop_reason":"stop"}`, scale: 1,
		nodes: []ports.MediaNode{{Label: "Box", Frame: []float64{10, 100, 50, 40}}}}
	verbs := mediaVerbs(w, media.opener())
	verbs.setLive("s1", liveRecord{Started: float64(time.Now().Add(-3*time.Second).UnixNano()) / 1e9, Tree: json.RawMessage(`{"nodes":[{"label":"Box","f":[10,100,50,40]}]}`)})
	m := &mediaCase{}
	reply, got, artifacts := m.serve(t, verbs, "motion", `{"action":"stop","dir":"/home/a/out"}`)
	if reply.Code != 0 || string(got["ok"]) != "true" || string(got["frames_kept"]) != "240" || string(got["frames"]) != "240" || text(t, got["out"]) != "/home/a/out" {
		t.Fatalf("stop: %v (exit %d)", got, reply.Code)
	}
	if !strings.HasPrefix(text(t, got["next"]), "frostline record analyze /home/a/out --element ") || string(got["time_base"]) != `"device"` {
		t.Errorf("next/time_base: %v", got)
	}
	if len(artifacts) != 1 || artifacts[0].name != "dir" || artifacts[0].kind != wire.ArtifactDir {
		t.Fatalf("artifacts %+v", artifacts)
	}
	files := untar(t, artifacts[0].body)
	for _, name := range []string{"motion.jsonl", "tree-start.json", "tree-stop.json", "motion-window.json", "summary.json"} {
		if files[name] == "" {
			t.Errorf("the folder lacks %s: %v", name, files)
		}
	}
	if files["motion.jsonl"] != motionFixture(t) {
		t.Errorf("motion.jsonl is not the ring's bytes")
	}
	if !strings.Contains(files["summary.json"], `"frames_kept": 240`) {
		t.Errorf("summary %s", files["summary.json"])
	}
	if strings.Join(media.removed, ",") != "frostline-motion.1.jsonl,frostline-motion.jsonl" {
		t.Errorf("the ring was not removed: %v", media.removed)
	}
}

func TestMotionStopRefusesBadLimitsAndAMissingFolder(t *testing.T) {
	t.Parallel()
	big := motionFixture(t) + strings.Repeat(`{"k":"meta"}`+"\n", 100_000)
	w := reviewWorld(map[string]string{"frames-live": "/", "frames-live/frostline-motion.jsonl": big})
	media := &fakeMedia{reply: `{"status":"ok","verb":"motion"}`}
	verbs := mediaVerbs(w, media.opener())
	m := &mediaCase{}
	_, got, artifacts := m.serve(t, verbs, "motion", `{"action":"stop","dir":"/home/a/out","max_mb":1}`)
	if !strings.HasPrefix(text(t, got["message"]), "the export is ") || !strings.HasSuffix(text(t, got["message"]), " MB, over --max-mb 1") || len(artifacts) != 0 {
		t.Errorf("over the limit: %v", got)
	}
	_, got, _ = m.serve(t, verbs, "motion", `{"action":"stop","dir":"/home/a/out","max_mb":0}`)
	if text(t, got["message"]) != "--max-mb must be finite and positive" {
		t.Errorf("zero limit: %v", got)
	}
	_, got, _ = m.serve(t, verbs, "motion", `{"action":"stop"}`)
	if text(t, got["message"]) != "motion stop DIR: where to write the export" || text(t, got["error"]) != "usage" {
		t.Errorf("no folder: %v", got)
	}
}

func TestMotionStartRefusesAnUnboundedRing(t *testing.T) {
	t.Parallel()
	media := &fakeMedia{reply: `{"status":"ok","verb":"motion","on":true}`}
	_, got, _ := (&mediaCase{}).serve(t, mediaVerbs(reviewWorld(nil), media.opener()), "motion", `{"action":"start","mb":100000}`)
	if text(t, got["error"]) != "usage" || len(media.sent) != 0 {
		t.Errorf("%v", got)
	}
}

// Many tiny entries are cheap to send and would hold every descriptor: the core holds a bounded number of them in all.
func TestFolderEntriesAreCountedInAllAndGivenBack(t *testing.T) {
	old := tarOpenLimit
	tarOpenLimit = tarOpen.Load() + 3
	defer func() { tarOpenLimit = old }()
	many := map[string]string{}
	for _, name := range []string{"a", "b", "c", "d", "e"} {
		many[name] = "x"
	}
	input, err := os.CreateTemp(t.TempDir(), "in-*.tar")
	if err != nil {
		t.Fatal(err)
	}
	if _, err = input.Write(tarOf(t, many)); err != nil {
		t.Fatal(err)
	}
	before := tarOpen.Load()
	if _, err = readTar(input, func(string) bool { return true }, 1<<20); !errors.Is(err, errTarBusy) {
		t.Fatalf("five entries over a limit of three: %v", err)
	}
	if got := tarOpen.Load(); got != before {
		t.Errorf("a refused folder left %d files counted", got-before)
	}
	delete(many, "d")
	delete(many, "e")
	if _, err = input.Seek(0, 0); err != nil {
		t.Fatal(err)
	}
	input2, _ := os.CreateTemp(t.TempDir(), "in-*.tar")
	_, _ = input2.Write(tarOf(t, many))
	files, err := readTar(input2, func(string) bool { return true }, 1<<20)
	if err != nil || tarOpen.Load() != before+3 {
		t.Fatalf("three entries: %v, counted %d", err, tarOpen.Load()-before)
	}
	files.close()
	files.close()
	if got := tarOpen.Load(); got != before {
		t.Errorf("closed twice, %d files still counted", got-before)
	}
}
