package hostfacts

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/ports"
)

// askBox is a stopBox whose device d1 runs session s1, with its run folder and frames under the state folder.
func askBox(t *testing.T) (*stopBox, *Stopper) {
	t.Helper()
	b := newStopBox(t)
	b.now = time.Unix(1_800_000_000, 123_456_789)
	for _, d := range []string{"runs/s1", "frames-s1"} {
		if err := os.MkdirAll(filepath.Join(b.state, d), 0o750); err != nil {
			t.Fatal(err)
		}
	}
	b.docs["d1"] = map[string]any{"id": "s1", "state": "ready", "run": b.run(), "frames": filepath.Join(b.state, "frames-s1")}
	s := b.stopper()
	s.execGrace, s.execKillWait = 300*time.Millisecond, time.Second
	return b, s
}

// set changes one field of device d1's session record.
func (b *stopBox) set(key string, v any) {
	doc := b.docs["d1"]
	if doc == nil {
		doc = map[string]any{}
		b.docs["d1"] = doc
	}
	doc[key] = v
}

func (b *stopBox) run() string { return filepath.Join(b.state, "runs", "s1") }

// asking is a stop named by its session, asked by this test's own process.
func asking(why string) ports.StopSpec {
	return ports.StopSpec{Session: "s1", Why: why, Timeout: 240, Caller: ports.StopCaller{PID: int32(os.Getpid()), UID: uint32(os.Getuid())}} //nolint:gosec // a pid and a uid
}

// byOfThisProcess is the stop record Python's stop_requester and json.dumps write for this process, with the separators given.
func byOfThisProcess(t *testing.T, comma, colon, why, addressed string) string {
	t.Helper()
	command, _ := procComm(os.Getpid()).(string)
	parent, _ := procComm(os.Getppid()).(string)
	pairs := []string{`"t"` + colon + "1800000000.123", `"why"` + colon + why, `"pid"` + colon + strconv.Itoa(os.Getpid()),
		`"uid"` + colon + strconv.Itoa(os.Getuid()), `"command"` + colon + strconv.Quote(command), `"verb"` + colon + `"down"`,
		`"parent"` + colon + strconv.Quote(parent), `"addressed"` + colon + addressed}
	return "{" + strings.Join(pairs, comma) + "}"
}

func TestAskWritesTheStopFileAndNotesItInPythonsFormat(t *testing.T) {
	b, s := askBox(t)
	got, err := s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking("  stop\tit  now "), "s1")
	if err != nil || got.Changed {
		t.Fatalf("%+v %v", got, err)
	}
	stop, err := os.ReadFile(filepath.Join(b.d1(), "stop-s1"))
	if err != nil {
		t.Fatal(err)
	}
	want := byOfThisProcess(t, ", ", ": ", `"stop it now"`, `{"session": "s1"}`) + "\n"
	if string(stop) != want {
		t.Fatalf("stop file\n got %s\nwant %s", stop, want)
	}
	compact := byOfThisProcess(t, ",", ":", `"stop it now"`, `{"session":"s1"}`)
	if string(got.By) != compact {
		t.Fatalf("by %s", got.By)
	}
	note, err := os.ReadFile(filepath.Join(b.run(), stopRequests))
	if err != nil {
		t.Fatal(err)
	}
	if string(note) != strings.TrimSuffix(compact, "}")+`,"action":"stop","session":"s1"}`+"\n" {
		t.Fatalf("note %s", note)
	}
	if st, err := os.Stat(filepath.Join(b.run(), stopRequests)); err != nil || st.Mode().Perm() != 0o600 {
		t.Fatalf("the note's mode: %v %v", st, err)
	}
	if string(got.ExecsStopped) != "[]" || string(got.Audio) != "null" || got.AliveAtDown {
		t.Fatalf("%+v", got)
	}
}

func TestACancelledAskWritesNoStopFile(t *testing.T) {
	b, s := askBox(t)
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	got, err := s.Ask(ctx, ports.RunAs{Device: "d1", Solo: true}, asking(""), "s1")
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("a cancelled ask answered %+v %v", got, err)
	}
	if _, err := os.Lstat(filepath.Join(b.d1(), "stop-s1")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("a cancelled ask wrote the stop file: %v", err)
	}
}

func TestAskOfASessionThatChangedAsksNothing(t *testing.T) {
	b, s := askBox(t)
	b.set("id", "s2")
	got, err := s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "s1")
	if err != nil || !got.Changed || got.Current != "s2" {
		t.Fatalf("%+v %v", got, err)
	}
	delete(b.docs, "d1")
	if got, err = s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "s1"); err != nil || !got.Changed || got.Current != "" {
		t.Fatalf("%+v %v", got, err)
	}
	if entries, _ := os.ReadDir(b.d1()); len(entries) != 0 {
		t.Fatalf("an ask of another session wrote %v", entries)
	}
	if _, err := os.Stat(filepath.Join(b.run(), stopRequests)); err == nil {
		t.Fatal("an ask of another session noted a stop")
	}
}

func TestRefuseNotesOnlyInTheDevicesOwnRun(t *testing.T) {
	b, s := askBox(t)
	w := asking("")
	w.Session = "b-bob"
	if err := s.Refuse(t.Context(), ports.RunAs{Device: "d1", Solo: true}, w, "session b-bob is not on device d1 now"); err != nil {
		t.Fatal(err)
	}
	note, err := os.ReadFile(filepath.Join(b.run(), stopRequests))
	if err != nil {
		t.Fatal(err)
	}
	want := strings.TrimSuffix(byOfThisProcess(t, ",", ":", "null", `{"session":"b-bob"}`), "}") +
		`,"action":"refused","session":"s1","message":"session b-bob is not on device d1 now"}` + "\n"
	if string(note) != want {
		t.Fatalf("note\n got %s\nwant %s", note, want)
	}
	if entries, _ := os.ReadDir(b.d1()); len(entries) != 0 {
		t.Fatalf("a refusal wrote %v", entries)
	}
	delete(b.docs, "d1")
	if err := s.Refuse(t.Context(), ports.RunAs{Device: "d1", Solo: true}, w, "x"); err != nil {
		t.Fatal(err)
	}
}

func TestTheStopNoteIsNeverALinkAndIsCapped(t *testing.T) {
	b, s := askBox(t)
	elsewhere := filepath.Join(t.TempDir(), "elsewhere")
	if err := os.Symlink(elsewhere, filepath.Join(b.run(), stopRequests)); err != nil {
		t.Fatal(err)
	}
	if err := s.Refuse(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "x"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(elsewhere); err == nil {
		t.Fatal("the note was written through a link")
	}
	if err := os.Remove(filepath.Join(b.run(), stopRequests)); err != nil {
		t.Fatal(err)
	}
	full := bytes.Repeat([]byte("x"), stopRequestsMax-10)
	if err := os.WriteFile(filepath.Join(b.run(), stopRequests), full, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := s.Refuse(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "x"); err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(filepath.Join(b.run(), stopRequests)); len(got) != len(full) {
		t.Fatalf("a full note grew to %d bytes", len(got))
	}
}

func TestTheStopRecordNamesTheCoreWhenNoProcessAsked(t *testing.T) {
	_, s := askBox(t)
	by := s.requester(ports.StopSpec{Unclaimed: true, Why: "token=abcdefghijklmnopqrstuvwxyz0123456789 " + strings.Repeat("é", 200)})
	var got struct {
		Addressed map[string]any `json:"addressed"`
		Why       string         `json:"why"`
		PID       int            `json:"pid"`
	}
	if err := json.Unmarshal(by.encode(",", ":"), &got); err != nil {
		t.Fatal(err)
	}
	if got.PID != os.Getpid() || len(got.Addressed) != 1 || got.Addressed["unclaimed"] != true {
		t.Fatalf("%+v", got)
	}
	if strings.Contains(got.Why, "abcdefghijklmnop") || len([]rune(got.Why)) > 160 {
		t.Fatalf("why is not scrubbed and capped: %q", got.Why)
	}
	if bytes.ContainsRune(by.encode(",", ":"), 'é') {
		t.Fatal("the record is not ASCII only, as json.dumps writes it")
	}
	if string(addressed(ports.StopSpec{}).encode(",", ":")) != `{"device":"default"}` {
		t.Fatal("a bare stop addresses the device")
	}
}

// holder starts a process that holds lock as `frostline exec` holds its slot, and its record in the slot's file.
func holder(t *testing.T, slots, slot, session string, start int64) *exec.Cmd {
	t.Helper()
	cmd, _ := holderWith(t, slots, slot, session, start, "")
	return cmd
}

// holderWith is holder whose process first starts child (a shell command) below itself, as a tool an exec runs does.
func holderWith(t *testing.T, slots, slot, session string, start int64, child string) (*exec.Cmd, int) {
	t.Helper()
	cmd := exec.CommandContext(t.Context(), "python3", "-c", //nolint:gosec // the test's own holder
		"import fcntl,subprocess,sys,time\nf=open(sys.argv[1],'w')\nfcntl.flock(f,fcntl.LOCK_EX)\n"+
			"c=subprocess.Popen(sys.argv[2],shell=True) if sys.argv[2] else None\nprint('held',c.pid if c else 0,flush=True)\ntime.sleep(60)",
		filepath.Join(slots, slot+".lock"), child)
	out, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err = cmd.Start(); err != nil {
		t.Skipf("cannot start a holder: %v", err)
	}
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	line, _ := bufio.NewReader(out).ReadString('\n')
	if !strings.HasPrefix(line, "held ") {
		t.Fatalf("the holder said %q", line)
	}
	kid, _ := strconv.Atoi(strings.TrimSpace(strings.TrimPrefix(line, "held ")))
	if start == 0 {
		start = startTicks(cmd.Process.Pid)
	}
	rec := map[string]any{"pid": cmd.Process.Pid, "start": start, "program": "xcodebuild", "session": session}
	raw, err := json.Marshal(rec)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(slots, slot+".json"), raw, 0o600); err != nil {
		t.Fatal(err)
	}
	return cmd, kid
}

func TestAskEndsThisSessionsExecsOnly(t *testing.T) {
	b, s := askBox(t)
	slots := filepath.Join(b.d1(), "exec-slots")
	if err := os.Mkdir(slots, 0o700); err != nil {
		t.Fatal(err)
	}
	mine := holder(t, slots, "0", "s1", 0)
	other := holder(t, slots, "1", "s2", 0)
	changed := holder(t, slots, "2", "", 12345)
	if err := os.WriteFile(filepath.Join(slots, "3.lock"), nil, 0o600); err != nil { // a free slot
		t.Fatal(err)
	}
	got, err := s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "s1")
	if err != nil {
		t.Fatal(err)
	}
	want := fmt.Sprintf(`[{"slot":"0","pid":%d,"program":"xcodebuild","killed":[%d],"released":true},`+
		`{"slot":"1","pid":%d,"program":"xcodebuild","left_alone":true,"session":"s2"},`+
		`{"slot":"2","pid":%d,"program":"xcodebuild","error":"holder-changed"}]`, mine.Process.Pid, mine.Process.Pid, other.Process.Pid, changed.Process.Pid)
	if string(got.ExecsStopped) != want {
		t.Fatalf("execs\n got %s\nwant %s", got.ExecsStopped, want)
	}
	if err := mine.Wait(); err == nil {
		t.Fatal("this session's exec was not ended")
	}
	for _, c := range []*exec.Cmd{other, changed} {
		if !slotHeld(filepath.Join(slots, strconv.Itoa(map[*exec.Cmd]int{other: 1, changed: 2}[c])+".lock")) {
			t.Fatal("another session's exec, or a holder that changed, was ended")
		}
	}
}

func TestAskSaysWhetherTheAppRunsBelowTheSession(t *testing.T) {
	b, s := askBox(t)
	child := exec.CommandContext(t.Context(), "sleep", "60")
	if err := child.Start(); err != nil {
		t.Skipf("cannot start a process: %v", err)
	}
	t.Cleanup(func() { _ = child.Process.Kill(); _ = child.Wait() })
	if err := os.WriteFile(filepath.Join(b.state, "frames-s1", "client-pid.txt"), []byte(strconv.Itoa(child.Process.Pid)+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	got, err := s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "s1")
	if err != nil || got.AliveAtDown {
		t.Fatalf("an app with no runner named was taken for alive: %+v %v", got, err)
	}
	b.set("runsh_pid", os.Getpid())
	if got, err = s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "s1"); err != nil || !got.AliveAtDown {
		t.Fatalf("the app below the runner is not alive: %+v %v", got, err)
	}
}

// A second stop of a session finds its app gone because the first one ended it. The first stop's file says so and, once the
// supervisor has removed that, the record does.
func TestAskSaysTheSessionWasEndingAlready(t *testing.T) {
	for state, removed := range map[string]bool{"ready": false, "stopping": true, "ended": true, "failed": true} {
		b, s := askBox(t)
		for i, want := range []bool{false, true} {
			got, err := s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "s1")
			if err != nil || got.AliveAtDown || got.Again != want {
				t.Fatalf("%s, stop %d: %+v %v", state, i+1, got, err)
			}
			b.set("state", state)
			if removed {
				if err := os.Remove(filepath.Join(b.d1(), "stop-s1")); err != nil {
					t.Fatal(err)
				}
			}
		}
	}
}

func TestAskKeepsTheAudioWithAHeaderForTheBytesOnDisk(t *testing.T) {
	b, s := askBox(t)
	audio := filepath.Join(b.state, "frames-s1", "audio")
	if err := os.Mkdir(audio, 0o700); err != nil {
		t.Fatal(err)
	}
	pcm := bytes.Repeat([]byte{1, 2, 3, 4}, 1000)
	wav := append(append(make([]byte, 44), pcm...), 9, 9) // a stale header and a partial frame
	if err := os.WriteFile(filepath.Join(audio, "device.wav"), wav, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(audio, "device.json"), []byte(`{"rate": 44100}`), 0o600); err != nil { // below the budget's rate
		t.Fatal(err)
	}
	got, err := s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "s1")
	if err != nil {
		t.Fatal(err)
	}
	if want := fmt.Sprintf(`{"dir":%q,"bytes":%d}`, filepath.Join(b.run(), "audio"), 44+len(pcm)); string(got.Audio) != want {
		t.Fatalf("audio %s, want %s", got.Audio, want)
	}
	copied, err := os.ReadFile(filepath.Join(b.run(), "audio", "device.wav"))
	if err != nil {
		t.Fatal(err)
	}
	header := copied[:44]
	if string(header[:4]) != "RIFF" || binary.LittleEndian.Uint32(header[4:]) != 36+4000 || binary.LittleEndian.Uint32(header[24:]) != 44100 ||
		binary.LittleEndian.Uint32(header[28:]) != 44100*4 || binary.LittleEndian.Uint32(header[40:]) != 4000 || !bytes.Equal(copied[44:], pcm) {
		t.Fatalf("header % x", header)
	}
	if meta, _ := os.ReadFile(filepath.Join(b.run(), "audio", "device.json")); string(meta) != `{"rate": 44100}` {
		t.Fatalf("meta %s", meta)
	}
}

func TestTheAudioCopyNeverFollowsALinkTheDevicePlanted(t *testing.T) {
	b, s := askBox(t)
	audio := filepath.Join(b.state, "frames-s1", "audio")
	if err := os.Mkdir(audio, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(audio, "device.wav"), make([]byte, 44+8), 0o600); err != nil {
		t.Fatal(err)
	}
	elsewhere := t.TempDir()
	if err := os.Symlink(elsewhere, filepath.Join(b.run(), "audio")); err != nil {
		t.Fatal(err)
	}
	got, err := s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "s1")
	if err != nil || !bytes.HasPrefix(got.Audio, []byte(`{"error":`)) {
		t.Fatalf("%s %v", got.Audio, err)
	}
	if entries, _ := os.ReadDir(elsewhere); len(entries) != 0 {
		t.Fatalf("the copy went through the link: %v", entries)
	}
	if _, err := os.Stat(filepath.Join(b.d1(), "stop-s1")); err != nil {
		t.Fatal("a failed audio copy failed the stop")
	}
}

func TestAskTellsAStandbyToTearDown(t *testing.T) {
	b, s := askBox(t)
	const launch = "20261206T101010Z-abcd"
	control := filepath.Join(b.state, "control", launch)
	if err := os.MkdirAll(control, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(filepath.Join(b.state, "control"), 0o750); err != nil { //nolint:gosec // the host's control root, as the runner makes it
		t.Fatal(err)
	}
	b.set("app_run", filepath.Join(b.state, "launch", "r", launch))
	if _, err := s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "s1"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(control, "teardown")); err == nil {
		t.Fatal("a session that is no standby was told to tear down")
	}
	b.set("standby", map[string]any{"pool": true})
	if _, err := s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "s1"); err != nil {
		t.Fatal(err)
	}
	body, err := os.ReadFile(filepath.Join(control, "teardown")) //nolint:gosec // the test's own folder
	if err != nil || string(body) != `{"t": 1800000000.1234567}` {
		t.Fatalf("teardown %q %v", body, err)
	}
	if entries, _ := os.ReadDir(control); len(entries) != 1 {
		t.Fatalf("the control folder holds %v", entries)
	}
}

// The stop file and the stop notes are what Python wrote, byte for byte, on the same fixture: the oracle runs frostline_core's
// stop_requester and note_stop (testdata/stop_ask_oracle.py). The audio copy is what Python's _keep_audio wrote and answered on
// this fixture, recorded in testdata/stop_audio_golden.json before L3c deleted it (its last caller was lab_down.py).
func TestAskAndRefuseWriteWhatPythonWrote(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	b, s := askBox(t)
	audio := filepath.Join(b.state, "frames-s1", "audio")
	if err := os.Mkdir(audio, 0o700); err != nil {
		t.Fatal(err)
	}
	wav := append(make([]byte, 44), bytes.Repeat([]byte{7, 0, 250, 1}, 3001)...)
	if err := os.WriteFile(filepath.Join(audio, "device.wav"), append(wav, 1, 2, 3), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(audio, "device.json"), []byte(`{"rate": 24000, "channels": 2}`), 0o600); err != nil {
		t.Fatal(err)
	}
	w := asking("  the keeper's   <stop> & token=sk_live_abcdefghijklmnopqrstuvwxyz0123 for café\n")
	started := 1_799_999_000.25
	w.StartedBefore, w.Unclaimed = &started, true
	const why = "session s9 is not on device d1 now (it runs session s1)"
	as := ports.RunAs{Device: "d1", Solo: true}
	if err := s.Refuse(t.Context(), as, w, why); err != nil {
		t.Fatal(err)
	}
	got, err := s.Ask(t.Context(), as, w, "s1")
	if err != nil {
		t.Fatal(err)
	}
	goStop, err := os.ReadFile(filepath.Join(b.d1(), "stop-s1"))
	if err != nil {
		t.Fatal(err)
	}
	var by struct {
		Parent  *string `json:"parent"`
		Command string  `json:"command"`
		PID     int     `json:"pid"`
		UID     int     `json:"uid"`
	}
	if err = json.Unmarshal(goStop, &by); err != nil {
		t.Fatal(err)
	}
	pyRun := filepath.Join(t.TempDir(), "run")
	if err = os.Mkdir(pyRun, 0o750); err != nil {
		t.Fatal(err)
	}
	req, err := json.Marshal(map[string]any{"sid": "s1", "run": pyRun, "pid": by.PID,
		"uid": by.UID, "parent": by.Parent, "command": by.Command, "t": epochS(b.now), "why": w.Why, "message": why,
		"addressed": map[string]any{"session": "s1", "started_before": started, "unclaimed": true}})
	if err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), "python3", "-I", filepath.Join("testdata", "stop_ask_oracle.py"), //nolint:gosec // the kit's own oracle
		filepath.Join("..", "..", "..", "stack", "tools"))
	cmd.Stdin = bytes.NewReader(req)
	cmd.Env = append(os.Environ(), "TMPDIR="+t.TempDir())
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	raw, err := cmd.Output()
	if err != nil {
		t.Fatalf("oracle: %v\n%s", err, stderr.String())
	}
	var py struct {
		Stop string `json:"stop"`
	}
	if err := json.Unmarshal(raw, &py); err != nil {
		t.Fatalf("oracle output %s: %v", raw, err)
	}
	if string(goStop) != py.Stop {
		t.Errorf("stop file\n  go %s\n  py %s", goStop, py.Stop)
	}
	goFile, goErr := os.ReadFile(filepath.Join(b.run(), stopRequests)) //nolint:gosec // the test's own folder
	pyFile, pyErr := os.ReadFile(filepath.Join(pyRun, stopRequests))   //nolint:gosec // the test's own folder
	if goErr != nil || pyErr != nil || !bytes.Equal(goFile, pyFile) {
		t.Errorf("%s differs (%v %v)\n  go %.400s\n  py %.400s", stopRequests, goErr, pyErr, goFile, pyFile)
	}
	audioIsGolden(t, b.run(), got.Audio)
}

// audioIsGolden checks the audio copy in RUN/audio and the stop's audio answer against Python's, recorded on the fixture of
// TestAskAndRefuseWriteWhatPythonWrote (testdata/stop_audio_golden.json).
func audioIsGolden(t *testing.T, run string, answer json.RawMessage) {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("testdata", "stop_audio_golden.json"))
	if err != nil {
		t.Fatal(err)
	}
	var want struct {
		JSON string `json:"device.json"`
		WAV  struct {
			SHA256 string `json:"sha256"`
			Header string `json:"header"`
			Size   int    `json:"size"`
		} `json:"device.wav"`
		Bytes int `json:"bytes"`
	}
	if err = json.Unmarshal(raw, &want); err != nil {
		t.Fatal(err)
	}
	wav, err := os.ReadFile(filepath.Join(run, "audio", "device.wav")) //nolint:gosec // the test's own folder
	if err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256(wav)
	if len(wav) != want.WAV.Size || len(wav) < 44 || hex.EncodeToString(wav[:44]) != want.WAV.Header || hex.EncodeToString(sum[:]) != want.WAV.SHA256 {
		t.Errorf("device.wav differs from Python's: %d bytes, header %x", len(wav), wav[:min(44, len(wav))])
	}
	if meta, err := os.ReadFile(filepath.Join(run, "audio", "device.json")); err != nil || string(meta) != want.JSON { //nolint:gosec // the test's own folder
		t.Errorf("device.json %q (%v), Python's %q", meta, err, want.JSON)
	}
	if wantAnswer := fmt.Sprintf(`{"dir":%q,"bytes":%d}`, filepath.Join(run, "audio"), want.Bytes); string(answer) != wantAnswer {
		t.Errorf("audio answer %s, Python's %s", answer, wantAnswer)
	}
}

func TestAskEndsTheHoldersDescendantsTooAndAnUnknownHolderIsNamed(t *testing.T) {
	b, s := askBox(t)
	slots := filepath.Join(b.d1(), "exec-slots")
	if err := os.Mkdir(slots, 0o700); err != nil {
		t.Fatal(err)
	}
	tool, kid := holderWith(t, slots, "0", "s1", 0, "exec sleep 60")
	if kid <= 0 {
		t.Fatal("the holder started no child")
	}
	unknown := holder(t, slots, "1", "s1", 0)
	if err := os.Remove(filepath.Join(slots, "1.json")); err != nil {
		t.Fatal(err)
	}
	got, err := s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "s1")
	if err != nil {
		t.Fatal(err)
	}
	want := fmt.Sprintf(`[{"slot":"0","pid":%d,"program":"xcodebuild","killed":[%d,%d],"released":true},{"slot":"1","error":"holder-unknown"}]`,
		tool.Process.Pid, tool.Process.Pid, kid)
	if string(got.ExecsStopped) != want {
		t.Fatalf("execs\n got %s\nwant %s", got.ExecsStopped, want)
	}
	if gone, err := WaitExit(t.Context(), kid, 5*time.Second); err != nil || !gone { // signalled: its exit is the kernel's to finish
		t.Fatalf("the tool's child %d still runs: %v", kid, err)
	}
	if !slotHeld(filepath.Join(slots, "1.lock")) || unknown.ProcessState != nil {
		t.Fatal("a holder no record names was ended")
	}
}

func TestTheStopNoteIsNeverAHardLink(t *testing.T) {
	b, s := askBox(t)
	other := filepath.Join(b.state, "other.jsonl")
	if err := os.WriteFile(other, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(other, filepath.Join(b.run(), stopRequests)); err != nil {
		t.Fatal(err)
	}
	if err := s.Refuse(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "x"); err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(other); len(got) != 0 { //nolint:gosec // the test's own file
		t.Fatalf("the note was appended through a hard link: %s", got)
	}
}

func TestTheAudioCopyIsNoLongerThanTheSessionRan(t *testing.T) {
	b, s := askBox(t)
	b.set("t_up", epochS(b.now)-10) // ten seconds of session
	audio := filepath.Join(b.state, "frames-s1", "audio")
	if err := os.Mkdir(audio, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(audio, "device.json"), []byte(`{"rate": 1073741823}`), 0o600); err != nil { // the device's own word
		t.Fatal(err)
	}
	wav, err := os.Create(filepath.Join(audio, "device.wav")) //nolint:gosec // the test's own frames
	if err != nil {
		t.Fatal(err)
	}
	if err = wav.Truncate(1 << 30); err != nil { // a sparse gigabyte the device wrote nothing into
		t.Fatal(err)
	}
	_ = wav.Close()
	got, err := s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "s1")
	if err != nil {
		t.Fatal(err)
	}
	limit := 44 + (10+audioSlack)*48000*4
	st, err := os.Stat(filepath.Join(b.run(), "audio", "device.wav"))
	if err != nil || float64(st.Size()) > limit+4 {
		t.Fatalf("the copy is %v bytes (limit %v): %s %v", st, limit, got.Audio, err)
	}
	if entries, _ := os.ReadDir(filepath.Join(b.run(), "audio")); len(entries) != 2 { // device.wav and device.json, no temporary file
		t.Fatalf("the audio folder holds %v", entries)
	}
}

func TestTheStopRecordNamesTheCallerOnlyWhileItIsTheCallersProcess(t *testing.T) {
	_, s := askBox(t)
	child := exec.CommandContext(t.Context(), "cat")
	in, err := child.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	out, err := child.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := child.Start(); err != nil {
		t.Skipf("cannot start a process: %v", err)
	}
	t.Cleanup(func() { _ = child.Process.Kill(); _ = child.Wait() })
	// Start returns a moment before Linux gives the child its new name. Once cat answers, it has it.
	if _, err := in.Write([]byte("?")); err != nil {
		t.Fatal(err)
	}
	if _, err := io.ReadFull(out, make([]byte, 1)); err != nil {
		t.Fatal(err)
	}
	me := uint32(os.Getuid())                                                                                                    //nolint:gosec // a uid
	by := string(s.requester(ports.StopSpec{Caller: ports.StopCaller{PID: int32(child.Process.Pid), UID: me}}).encode(",", ":")) //nolint:gosec // a pid
	parent, _ := procComm(os.Getpid()).(string)
	if !strings.Contains(by, fmt.Sprintf(`"pid":%d,"uid":%d,"command":"cat","verb":"down","parent":%q`, child.Process.Pid, me, parent)) {
		t.Fatalf("the caller is not named: %s", by)
	}
	// pid 1 is not the caller's account's: a caller that went away and left its pid to another
	by = string(s.requester(ports.StopSpec{Caller: ports.StopCaller{PID: 1, UID: me + 1}}).encode(",", ":"))
	if !strings.Contains(by, fmt.Sprintf(`"pid":1,"uid":%d,"command":"frostline","verb":"down","parent":null`, me+1)) {
		t.Fatalf("another account's process is named: %s", by)
	}
}

func TestAListedDescendantThatIsNoLongerTheHoldersIsNotPinned(t *testing.T) {
	stranger := exec.CommandContext(t.Context(), "sleep", "60") // a child of the test, not of the holder
	if err := stranger.Start(); err != nil {
		t.Skipf("cannot start a process: %v", err)
	}
	t.Cleanup(func() { _ = stranger.Process.Kill(); _ = stranger.Wait() })
	slots := t.TempDir()
	tool := holder(t, slots, "0", "s1", 0)
	start := startTicks(tool.Process.Pid)
	victims, ok := pinVictims(tool.Process.Pid, &start, []int{tool.Process.Pid, stranger.Process.Pid})
	if !ok {
		t.Fatal("the holder was not pinned")
	}
	for _, v := range victims {
		_ = unix.Close(v.fd)
		if v.pid == stranger.Process.Pid {
			t.Fatal("a process that is not below the holder was pinned")
		}
	}
	wrong := start + 1
	if _, ok := pinVictims(tool.Process.Pid, &wrong, nil); ok {
		t.Fatal("a holder with another start was pinned")
	}
}

func TestTheAudioCopyWritesIntoNoFileTheDeviceLinked(t *testing.T) {
	b, s := askBox(t)
	audio := filepath.Join(b.state, "frames-s1", "audio")
	if err := os.Mkdir(audio, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(audio, "device.wav"), make([]byte, 44+8), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(b.run(), "audio"), 0o750); err != nil {
		t.Fatal(err)
	}
	other := filepath.Join(b.state, "precious")
	if err := os.WriteFile(other, []byte("keep"), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"device.wav", ".device.wav.tmp"} {
		if err := os.Link(other, filepath.Join(b.run(), "audio", name)); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), "s1"); err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(other); string(got) != "keep" { //nolint:gosec // the test's own file
		t.Fatalf("the copy wrote into a linked file: %q", got)
	}
}

// An app runs in its launch's own systemd unit, never below run.sh: the stop must read the record's unit, or belowSession walks
// run.sh's children, never finds the app, and a live app reads as gone at its down (every app then learned the services).
func TestTheStopFindsTheAppInTheLaunchUnitTheRecordNames(t *testing.T) {
	b, s := askBox(t)
	const unit = "ios-linux-app-h85-I-20261213T201438Z-8e4ab8"
	if err := os.MkdirAll(filepath.Join(b.state, "controller-runs", "app-h85-I-20261213T201438Z-8e4ab8"), 0o700); err != nil {
		t.Fatal(err)
	}
	session := s.session([]byte(`{"unit": "` + unit + `", "runsh_pid": 7}`))
	if session.Unit != unit {
		t.Fatalf("the stop's session has unit %q, want the record's %q", session.Unit, unit)
	}
	if got, ok := ownLaunchUnit(&session.ControlSession); !ok || got != unit+".service" {
		t.Fatalf("the stop does not check the launch unit: %q %v", got, ok)
	}
}
