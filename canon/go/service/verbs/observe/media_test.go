package observeverbs

import (
	"archive/tar"
	"bytes"
	"context"
	"encoding/hex"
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
	role    principal.Role // the caller's role (default: the service user)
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
	role := m.role
	if role == "" {
		role = principal.RoleService
	}
	call := &service.Request{
		Caller: service.Caller{Principal: principal.Principal{Role: role}, RunOwnerOnly: m.owner},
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
		call.Team, call.Principal = true, principal.Principal{Account: m.account, Role: principal.RoleMember, UID: 1001}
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
	return &Verbs{Logs: &worldHost{w: w, alive: true, session: "ready"}, Facts: worldFacts{owners: w.Owners}, Clock: clock, Media: media}
}

func text(t *testing.T, raw json.RawMessage) string {
	t.Helper()
	var s string
	_ = json.Unmarshal(raw, &s)
	return s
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

func audioWorld(t *testing.T) *oracleWorld {
	t.Helper()
	return reviewWorld(map[string]string{"frames-live": "/", "frames-live/audio": "/", "frames-live/audio/device.wav": fixture(t, "audio/device.wav"),
		"frames-live/audio/device.json": fixture(t, "audio/device.json")})
}

func audioOracle(t *testing.T) map[string]json.RawMessage {
	t.Helper()
	var out map[string]json.RawMessage
	if err := json.Unmarshal([]byte(fixture(t, "audio/oracle.json")), &out); err != nil {
		t.Fatal(err)
	}
	return out
}

func decodeValue(t *testing.T, raw json.RawMessage) any {
	t.Helper()
	var v any
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatal(err)
	}
	return v
}

// The levels of the capture are the Python verb's, window by window.
func TestAudioStatsEqualPython(t *testing.T) {
	t.Parallel()
	w := audioWorld(t)
	want := audioOracle(t)
	for window, key := range map[string]string{"1": "w1", "0.5": "w05", "3": "w3"} {
		m := &mediaCase{}
		_, got, _ := m.serve(t, mediaVerbs(w, nil), "audio", `{"window":`+window+`,"per_window":true}`)
		var stats, expected map[string]any
		if err := json.Unmarshal(got["stats"], &stats); err != nil {
			t.Fatalf("window %s: %s", window, got["stats"])
		}
		_ = json.Unmarshal(want[key], &expected)
		delete(stats, "path")
		delete(expected, "path")
		sameValues(t, "stats["+window+"]", expected, stats, 1e-9)
		if text(t, got["capture"]) != "live" || text(t, got["dir"]) != "/s/frames-live/audio" || text(t, got["session"]) != "s1" {
			t.Errorf("answer %s", got)
		}
	}
	m := &mediaCase{}
	_, got, _ := m.serve(t, mediaVerbs(w, nil), "audio", `{}`)
	var stats map[string]json.RawMessage
	_ = json.Unmarshal(got["stats"], &stats)
	if _, has := stats["per_window"]; has {
		t.Errorf("per_window without the flag: %s", got["stats"])
	}
}

// --out hands the caller a WAV whose header is written for the bytes on disk, and says what it holds.
func TestAudioCopyHasAHeaderForTheBytesOnDisk(t *testing.T) {
	t.Parallel()
	w := audioWorld(t)
	want := audioOracle(t)
	m := &mediaCase{}
	_, got, artifacts := m.serve(t, mediaVerbs(w, nil), "audio", `{"out":"/home/a/sound.wav"}`)
	if len(artifacts) != 1 || artifacts[0].name != "out" || artifacts[0].kind != wire.ArtifactFile {
		t.Fatalf("artifacts %+v", artifacts)
	}
	var header string
	_ = json.Unmarshal(want["copy_header"], &header)
	if hex.EncodeToString(artifacts[0].body[:44]) != header {
		t.Errorf("header %x, want %s", artifacts[0].body[:44], header)
	}
	var copyOracle map[string]any
	_ = json.Unmarshal(want["copy"], &copyOracle)
	var copied map[string]any
	_ = json.Unmarshal(got["copy"], &copied)
	if copied["frames"] != copyOracle["frames"] || copied["seconds"] != copyOracle["seconds"] || copied["path"] != "/home/a/sound.wav" {
		t.Errorf("copy %v, want %v", copied, copyOracle)
	}
	if frames, _ := copyOracle["frames"].(float64); int64(len(artifacts[0].body)) != 44+int64(frames)*4 {
		t.Errorf("copy is %d bytes", len(artifacts[0].body))
	}
}

// A session with no capture says which of three it is.
func TestNoAudioSaysWhich(t *testing.T) {
	t.Parallel()
	cases := []struct {
		files map[string]string
		env   map[string]string
		why   string
	}{
		{map[string]string{"frames-live": "/"}, nil, "audio-server-off"},
		{map[string]string{"frames-live": "/", "frames-live/audio": "/"}, nil, "nothing-played"},
		{map[string]string{"frames-live": "/"}, map[string]string{"FROSTLINE_AUDIO_CAPTURE": "0"}, "capture-off"},
	}
	for _, c := range cases {
		m := &mediaCase{env: c.env}
		reply, got, _ := m.serve(t, mediaVerbs(reviewWorld(c.files), nil), "audio", `{}`)
		if text(t, got["error"]) != "not-found" || text(t, got["why"]) != c.why || reply.Code != 7 || text(t, got["next"]) == "" {
			t.Errorf("%s: %v (exit %d)", c.why, got, reply.Code)
		}
	}
	w := reviewWorld(nil)
	host := &worldHost{w: w, session: ""}
	clock := Clock{Now: func() time.Time { return time.Unix(0, int64(w.Now*1e9)) }}
	m := &mediaCase{}
	reply, got, _ := m.serve(t, &Verbs{Logs: host, Facts: worldFacts{owners: w.Owners}, Clock: clock}, "audio", `{}`)
	if text(t, got["error"]) != "no-session" || text(t, got["message"]) != "no frostline session" || reply.Code != 3 {
		t.Errorf("no session: %v (exit %d)", got, reply.Code)
	}
}

// A member reads the audio of a device that is theirs, not another member's.
func TestAudioRefusesAnotherMembersDevice(t *testing.T) {
	t.Parallel()
	w := audioWorld(t)
	w.Owners["bobdev"] = "bob"
	m := &mediaCase{account: "alice", device: "bobdev"}
	reply, got, _ := m.serve(t, mediaVerbs(w, nil), "audio", `{}`)
	if text(t, got["error"]) != "permission" || reply.Code != 2 || strings.Contains(string(got["message"]), "/s/frames-live") {
		t.Errorf("another member's device: %v (exit %d)", got, reply.Code)
	}
}

// A take names the session it was recorded from; on a team box only the stored session record counts.
func TestAudioMuxRefusesATakeThatNamesAnotherMembersSession(t *testing.T) {
	t.Parallel()
	w := audioWorld(t)
	w.Owners["bobdev"] = "bob"
	take := func(session string) []byte {
		ident, _ := json.Marshal(map[string]string{"session": session, "run": "/s/runs/r-live", "frames": "/s/frames-live"})
		return tarOf(t, map[string]string{"session.json": string(ident), "frames.json": `{"frames":[]}`})
	}
	for name, session := range map[string]string{"another member's": "s1", "forged": "not-the-run-session"} {
		m := &mediaCase{account: "alice", device: "alicedev", input: take(session)}
		verbs := mediaVerbs(w, nil)
		// the stored record is bob's: the run belongs to a device alice does not own
		w.Owners["alicedev"] = "alice"
		reply, got, artifacts := m.serve(t, verbs, "audio", `{"mux":"/home/a/take","out":"/home/a/m.mp4"}`)
		if text(t, got["error"]) != "permission" || reply.Code != 2 || len(artifacts) != 0 {
			t.Errorf("%s: %v (exit %d, %d artifacts)", name, got, reply.Code, len(artifacts))
		}
		if strings.Contains(string(got["message"]), "/s/frames-live") {
			t.Errorf("%s: the refusal names the other member's folder: %s", name, got["message"])
		}
	}
	m := &mediaCase{}
	reply, got, _ := m.serve(t, mediaVerbs(w, nil), "audio", `{"mux":"/home/a/take","out":"/home/a/m.mp4"}`)
	if text(t, got["error"]) != "permission" || text(t, got["message"]) != "The recording has no verifiable source session." || reply.Code != 2 {
		t.Errorf("no folder: %v", got)
	}
}

// --mux needs somewhere to put the video.
func TestAudioMuxNeedsAnOut(t *testing.T) {
	t.Parallel()
	w := audioWorld(t)
	ident, _ := json.Marshal(map[string]string{"session": "s1", "run": "/s/runs/r-live", "frames": "/s/frames-live"})
	m := &mediaCase{input: tarOf(t, map[string]string{"session.json": string(ident), "frames.json": `{"frames":[]}`})}
	reply, got, _ := m.serve(t, mediaVerbs(w, nil), "audio", `{"mux":"/home/a/take"}`)
	if text(t, got["error"]) != "usage" || text(t, got["message"]) != "--mux needs --out FILE.mp4 (or .mkv)" || reply.Code != 2 {
		t.Errorf("%v", got)
	}
}

type fakeMedia struct {
	reply   string
	owner   model.Owner
	nodes   []ports.MediaNode
	removed []string
	sent    []string
	scale   int64
}

func (f *fakeMedia) Owner() model.Owner { return f.owner }
func (f *fakeMedia) TimeScale() int64   { return max(1, f.scale) }
func (f *fakeMedia) Close()             {}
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

func motionExport(t *testing.T) map[string]string {
	t.Helper()
	return map[string]string{"motion.jsonl": fixture(t, "motion/motion.jsonl"), "tree-start.json": fixture(t, "motion/tree-start.json")}
}

// The readers answer from the folder the caller names, as the Python verb did.
func TestMotionReadersAnswerFromTheCallersFolder(t *testing.T) {
	t.Parallel()
	var want map[string]json.RawMessage
	if err := json.Unmarshal([]byte(fixture(t, "motion/oracle.json")), &want); err != nil {
		t.Fatal(err)
	}
	m := &mediaCase{input: tarOf(t, motionExport(t))}
	verbs := mediaVerbs(reviewWorld(nil), nil)
	_, got, _ := m.serve(t, verbs, "motion", `{"action":"list","dir":"/home/a/take"}`)
	var list map[string]any
	_ = json.Unmarshal(want["list"], &list)
	delete(list, "dir")
	var answered map[string]any
	raw, _ := json.Marshal(got)
	_ = json.Unmarshal(raw, &answered)
	for _, k := range []string{"ok", "cmd", "ms", "dir"} {
		if _, has := answered[k]; !has {
			t.Errorf("answer lacks %s: %s", k, raw)
		}
		delete(answered, k)
	}
	sameValues(t, "list", list, answered, 1e-9)
	_, got, artifacts := m.serve(t, verbs, "motion", `{"action":"analyze","dir":"/home/a/take","element":"Fader","plot":"/home/a/curve.png"}`)
	var moves any
	_ = json.Unmarshal(got["moves"], &moves)
	var expected map[string]any
	_ = json.Unmarshal(want["analyze_Fader"], &expected)
	sameValues(t, "analyze_Fader", expected["moves"], moves, 1e-9)
	if len(artifacts) != 1 || artifacts[0].name != "plot" || !bytes.HasPrefix(artifacts[0].body, []byte("\x89PNG")) || text(t, got["plot"]) != "/home/a/curve.png" {
		t.Errorf("plot: %+v %s", artifacts, got["plot"])
	}
	_, got, _ = m.serve(t, verbs, "motion", `{"action":"timeline","dir":"/home/a/take","element":"Box","every":7,"fields":"x"}`)
	rows, _ := decodeValue(t, got["timeline"]).([]any)
	for _, row := range rows {
		if fields, _ := row.(map[string]any); len(fields) > 2 {
			t.Fatalf("fields x kept more than t and x: %v", row)
		}
	}
	_, got, _ = m.serve(t, verbs, "motion", `{"action":"stutter","dir":"/home/a/take","target_fps":60}`)
	var stutter map[string]any
	_ = json.Unmarshal(want["stutter_60"], &stutter)
	hitches, _ := stutter["hitches"].([]any)
	if decodeValue(t, got["hitch_count"]) != float64(len(hitches)) {
		t.Errorf("hitch_count %s, want %d", got["hitch_count"], len(hitches))
	}
	_, got, _ = m.serve(t, verbs, "motion", `{"action":"analyze","dir":"/home/a/take","element":"Nothing"}`)
	if text(t, got["error"]) != "usage" || !strings.HasPrefix(text(t, got["message"]), "no element labelled 'Nothing'") {
		t.Errorf("unknown element: %v", got)
	}
}

// A recording folder keeps its export in motion/, and a folder with none says where to look.
func TestMotionReadsARecordingsFolderAndRefusesAnEmptyOne(t *testing.T) {
	t.Parallel()
	nested := map[string]string{"motion/motion.jsonl": fixture(t, "motion/motion.jsonl")}
	m := &mediaCase{input: tarOf(t, nested)}
	_, got, _ := m.serve(t, mediaVerbs(reviewWorld(nil), nil), "motion", `{"action":"list","dir":"/home/a/rec"}`)
	if text(t, got["dir"]) != "/home/a/rec/motion" || string(got["ok"]) != "true" {
		t.Errorf("recording: %v", got)
	}
	m = &mediaCase{input: tarOf(t, map[string]string{"other.txt": "x"})}
	reply, got, _ := m.serve(t, mediaVerbs(reviewWorld(nil), nil), "motion", `{"action":"list","dir":"/home/a/empty"}`)
	if text(t, got["error"]) != "usage" || text(t, got["message"]) != "no motion export in /home/a/empty (frostline motion start, then stop DIR)" || reply.Code != 2 {
		t.Errorf("empty: %v", got)
	}
	m = &mediaCase{}
	_, got, _ = m.serve(t, mediaVerbs(reviewWorld(nil), nil), "motion", `{"action":"list"}`)
	if text(t, got["message"]) != "no motion export: name its directory" {
		t.Errorf("no folder: %v", got)
	}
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
	status := &fakeMedia{reply: `{"status":"ok","verb":"motion","on":false,"frames":0,"n":4,"queued_ms":1,"run_ms":2}`}
	_, got, _ = m.serve(t, mediaVerbs(w, status.opener()), "motion", `{"action":"status"}`)
	if string(got["ok"]) != "true" || got["n"] != nil || got["run_ms"] != nil || string(got["frames"]) != "0" {
		t.Errorf("status: %v", got)
	}
}

// A code-mode run reads only the runs its caller owns; a device with no session is no-session, never a silent success.
func TestMotionStartRefusesWhatIsNotTheCallers(t *testing.T) {
	t.Parallel()
	w := reviewWorld(nil)
	other := &fakeMedia{reply: `{"status":"ok","verb":"motion","on":true}`, owner: "bob"}
	m := &mediaCase{account: "alice", owner: true}
	reply, got, _ := m.serve(t, mediaVerbs(w, other.opener()), "motion", `{"action":"start"}`)
	if text(t, got["error"]) != "permission" || reply.Code != 2 || len(other.sent) != 0 {
		t.Errorf("another member's run: %v (exit %d, sent %v)", got, reply.Code, other.sent)
	}
	none := &worldHost{w: w, session: ""}
	clock := Clock{Now: func() time.Time { return time.Unix(0, int64(w.Now*1e9)) }}
	idle := &fakeMedia{reply: `{}`}
	reply, got, _ = (&mediaCase{}).serve(t, &Verbs{Logs: none, Facts: worldFacts{owners: w.Owners}, Clock: clock, Media: idle.opener()}, "motion", `{"action":"stop","dir":"/home/a/out"}`)
	if text(t, got["error"]) != "no-session" || reply.Code != 3 || len(idle.sent) != 0 {
		t.Errorf("no session: %v (exit %d)", got, reply.Code)
	}
}

// stop merges the ring, keeps the labels, gives the caller the folder, and the readers that name none read it.
func TestMotionStopDeliversTheExportAndKeepsItForTheReaders(t *testing.T) {
	t.Parallel()
	w := reviewWorld(map[string]string{"frames-live": "/", "frames-live/frostline-motion.jsonl": fixture(t, "motion/motion.jsonl")})
	media := &fakeMedia{reply: `{"status":"ok","verb":"motion","frames":240,"bytes":22429,"segments":1,"layers":4,"stop_reason":"stop"}`, scale: 1,
		nodes: []ports.MediaNode{{Label: "Box", Frame: []float64{10, 100, 50, 40}}}}
	verbs := mediaVerbs(w, media.opener())
	verbs.setLive("s1", liveRecord{Started: float64(time.Now().Add(-3*time.Second).UnixNano()) / 1e9, Tree: json.RawMessage(`{"nodes":[{"label":"Box","f":[10,100,50,40]}]}`)})
	m := &mediaCase{}
	reply, got, artifacts := m.serve(t, verbs, "motion", `{"action":"stop","dir":"/home/a/out"}`)
	if reply.Code != 0 || string(got["ok"]) != "true" || string(got["frames_kept"]) != "240" || string(got["frames"]) != "240" || text(t, got["out"]) != "/home/a/out" {
		t.Fatalf("stop: %v (exit %d)", got, reply.Code)
	}
	if !strings.HasPrefix(text(t, got["next"]), "frostline motion analyze /home/a/out --element ") || string(got["time_base"]) != `"device"` {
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
	if files["motion.jsonl"] != fixture(t, "motion/motion.jsonl") {
		t.Errorf("motion.jsonl is not the ring's bytes")
	}
	if !strings.Contains(files["summary.json"], `"frames_kept": 240`) {
		t.Errorf("summary %s", files["summary.json"])
	}
	if strings.Join(media.removed, ",") != "frostline-motion.1.jsonl,frostline-motion.jsonl" {
		t.Errorf("the ring was not removed: %v", media.removed)
	}
	// the readers that name no folder read the caller's last stop
	_, got, _ = m.serve(t, verbs, "motion", `{"action":"list"}`)
	if text(t, got["dir"]) != "/home/a/out" || string(got["frames"]) != "240" {
		t.Errorf("last stop: %v", got)
	}
	// another caller has none
	other := &mediaCase{account: "alice"}
	if _, got, _ := other.serve(t, verbs, "motion", `{"action":"list"}`); got["dir"] != nil || got["frames"] != nil {
		t.Errorf("another caller read %v", got)
	}
}

func TestMotionStopRefusesBadLimitsAndAMissingFolder(t *testing.T) {
	t.Parallel()
	big := fixture(t, "motion/motion.jsonl") + strings.Repeat(`{"k":"meta"}`+"\n", 100_000)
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

// What one member stopped is not read by another who comes through the same front.
func TestLastStopIsNotSharedAcrossDelegatedCallers(t *testing.T) {
	t.Parallel()
	w := reviewWorld(map[string]string{"frames-live": "/", "frames-live/frostline-motion.jsonl": fixture(t, "motion/motion.jsonl")})
	media := &fakeMedia{reply: `{"status":"ok","verb":"motion"}`}
	verbs := mediaVerbs(w, media.opener())
	(&mediaCase{}).serve(t, verbs, "motion", `{"action":"stop","dir":"/home/a/out"}`)
	stopper := &mediaCase{}
	_, got, _ := stopper.serve(t, verbs, "motion", `{"action":"list"}`)
	if string(got["ok"]) != "true" {
		t.Fatalf("the stopper reads their own: %v", got)
	}
	a := &service.Request{Caller: service.Caller{Principal: principal.Principal{UID: 7, Account: "alice"}}}
	b := &service.Request{Caller: service.Caller{Principal: principal.Principal{UID: 7, Account: "bob"}}}
	if callerKey(a) == callerKey(b) {
		t.Error("two members behind one uid share a last stop")
	}
}

func TestAudioRefusesWindowsAndRatesThatWouldExhaustTheCore(t *testing.T) {
	t.Parallel()
	w := audioWorld(t)
	for _, args := range []string{`{"window":100000}`, `{"window":0}`, `{"window":-1}`, `{"fps":0}`, `{"fps":100000}`} {
		reply, got, _ := (&mediaCase{}).serve(t, mediaVerbs(w, nil), "audio", args)
		if text(t, got["error"]) != "usage" || reply.Code != 2 {
			t.Errorf("%s: %v", args, got)
		}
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

// A capture on a short window of a long capture would hold a row per window in the shared core: it is refused with the number.
func TestAudioRefusesAWindowThatWouldMakeMillionsOfRows(t *testing.T) {
	t.Parallel()
	wav := fixture(t, "audio/device.wav")
	w := reviewWorld(map[string]string{"frames-live": "/", "frames-live/audio": "/", "frames-live/audio/device.wav": wav[:44] + strings.Repeat("\x00", 800000),
		"frames-live/audio/device.json": fixture(t, "audio/device.json")})
	reply, got, _ := (&mediaCase{}).serve(t, mediaVerbs(w, nil), "audio", `{"window":0.0001}`)
	if text(t, got["error"]) != "usage" || reply.Code != 2 || !strings.Contains(text(t, got["message"]), "more than 100000 windows") {
		t.Errorf("a window of 0.1 ms: %v", got)
	}
	if _, got, _ = (&mediaCase{}).serve(t, mediaVerbs(w, nil), "audio", `{"window":1}`); string(got["ok"]) != "true" {
		t.Errorf("an ordinary window: %v", got)
	}
}

// What a stop kept is read back on the device it was stopped on, and on no other the caller reads.
func TestLastStopIsReadOnlyOnItsDevice(t *testing.T) {
	t.Parallel()
	w := reviewWorld(map[string]string{"frames-live": "/", "frames-live/frostline-motion.jsonl": fixture(t, "motion/motion.jsonl")})
	media := &fakeMedia{reply: `{"status":"ok","verb":"motion"}`}
	verbs := mediaVerbs(w, media.opener())
	(&mediaCase{}).serve(t, verbs, "motion", `{"action":"stop","dir":"/home/a/out"}`)
	_, got, _ := (&mediaCase{}).serve(t, verbs, "motion", `{"action":"list"}`)
	if text(t, got["dir"]) != "/home/a/out" {
		t.Fatalf("on its own device the last stop is read: %v", got)
	}
	_, got, _ = (&mediaCase{device: "elsewhere"}).serve(t, verbs, "motion", `{"action":"list"}`)
	if text(t, got["dir"]) == "/home/a/out" {
		t.Errorf("another device read the last stop: %v", got)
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
