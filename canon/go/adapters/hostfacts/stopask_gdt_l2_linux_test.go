package hostfacts

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/ports"
)

// gdtL2Audio writes the device's audio capture into the session's frames: frames of PCM behind a stale header, and meta as
// its device.json (none when nil).
func gdtL2Audio(t *testing.T, b *stopBox, frames int, meta []byte) {
	t.Helper()
	audio := filepath.Join(b.state, "frames-s1", "audio")
	if err := os.Mkdir(audio, 0o700); err != nil {
		t.Fatal(err)
	}
	wav := append(make([]byte, 44), bytes.Repeat([]byte{1, 2, 3, 4}, frames)...)
	if err := os.WriteFile(filepath.Join(audio, "device.wav"), wav, 0o600); err != nil {
		t.Fatal(err)
	}
	if meta != nil {
		if err := os.WriteFile(filepath.Join(audio, "device.json"), meta, 0o600); err != nil {
			t.Fatal(err)
		}
	}
}

// gdtL2Rate is the sample rate the kept device.wav's header declares.
func gdtL2Rate(t *testing.T, b *stopBox) uint32 {
	t.Helper()
	copied, err := os.ReadFile(filepath.Join(b.run(), "audio", "device.wav"))
	if err != nil || len(copied) < 44 {
		t.Fatalf("the kept device.wav: %d bytes, %v", len(copied), err)
	}
	return binary.LittleEndian.Uint32(copied[24:])
}

func gdtL2Ask(t *testing.T, s *Stopper, sid string) (ports.StopAsk, error) {
	t.Helper()
	return s.Ask(t.Context(), ports.RunAs{Device: "d1", Solo: true}, asking(""), sid)
}

// L2-b: Python copied a device.json of any size and read its rate; Go reads at most 64 KiB of it. A larger one is not copied
// and the capture is kept at the default 48000 Hz, so a device cannot make the stop hold an unbounded file.
func TestADeviceJSONOver64KiBIsNotCopiedAndTheRateFallsBackTo48000(t *testing.T) {
	b, s := askBox(t)
	big := []byte(`{"rate": 24000, "pad": "` + strings.Repeat("x", 64<<10) + `"}`)
	gdtL2Audio(t, b, 100, big)
	got, err := gdtL2Ask(t, s, "s1")
	if err != nil {
		t.Fatal(err)
	}
	if want := fmt.Sprintf(`{"dir":%q,"bytes":%d}`, filepath.Join(b.run(), "audio"), 44+400); string(got.Audio) != want {
		t.Fatalf("audio %s, want %s (the wav is kept)", got.Audio, want)
	}
	if rate := gdtL2Rate(t, b); rate != 48000 {
		t.Fatalf("the header's rate is %d, not the default 48000", rate)
	}
	if _, err := os.Stat(filepath.Join(b.run(), "audio", "device.json")); !os.IsNotExist(err) {
		t.Fatalf("an oversized device.json was copied: %v", err)
	}
}

// L2-c: Python wrote the rate with struct.pack("I"), which raised on a rate that is not a whole number and failed the step;
// Go keeps the capture, writes the default 48000 Hz, and still copies device.json as written.
func TestANonIntegerRateGivesA48000HeaderWherePythonCrashed(t *testing.T) {
	for _, rate := range []string{"24000.5", "44100.0"} {
		t.Run(rate, func(t *testing.T) {
			b, s := askBox(t)
			meta := []byte(`{"rate": ` + rate + `}`)
			gdtL2Audio(t, b, 100, meta)
			got, err := gdtL2Ask(t, s, "s1")
			if err != nil || bytes.HasPrefix(got.Audio, []byte(`{"error"`)) {
				t.Fatalf("the stop or its audio failed: %s %v", got.Audio, err)
			}
			if r := gdtL2Rate(t, b); r != 48000 {
				t.Fatalf("the header's rate is %d, not the default 48000", r)
			}
			if kept, _ := os.ReadFile(filepath.Join(b.run(), "audio", "device.json")); !bytes.Equal(kept, meta) {
				t.Fatalf("device.json kept as %q", kept)
			}
		})
	}
}

// L2-d (the part Go keeps): a slot with no session tag is ended when the device runs the session being stopped.
func TestAnUntaggedExecSlotIsEndedWhileTheDeviceRunsTheSession(t *testing.T) {
	b, s := askBox(t)
	slots := filepath.Join(b.d1(), "exec-slots")
	if err := os.Mkdir(slots, 0o700); err != nil {
		t.Fatal(err)
	}
	old := holder(t, slots, "0", "", 0)
	got, err := gdtL2Ask(t, s, "s1")
	if err != nil {
		t.Fatal(err)
	}
	want := fmt.Sprintf(`[{"slot":"0","pid":%d,"program":"xcodebuild","killed":[%d],"released":true}]`, old.Process.Pid, old.Process.Pid)
	if string(got.ExecsStopped) != want {
		t.Fatalf("execs\n got %s\nwant %s", got.ExecsStopped, want)
	}
}

// L2-e: a session id that is not a plain file name fails the stop, where Python wrote STATE/stop-<id> through whatever it was.
func TestASessionIDThatIsNotAPlainNameFailsTheStopAndWritesNoStopFile(t *testing.T) {
	for _, sid := range []string{"a..b", "bad name", "a/b", "-lead", strings.Repeat("a", 129)} {
		t.Run(sid[:min(len(sid), 12)], func(t *testing.T) {
			b, s := askBox(t)
			b.set("id", sid)
			if _, err := gdtL2Ask(t, s, sid); err == nil || !strings.Contains(err.Error(), "not a plain name") {
				t.Fatalf("Ask of %q: %v", sid, err)
			}
			err := filepath.WalkDir(b.state, func(path string, _ os.DirEntry, werr error) error {
				if werr == nil && strings.HasPrefix(filepath.Base(path), "stop-") {
					t.Errorf("a stop file was written: %s", path)
				}
				return werr
			})
			if err != nil {
				t.Fatal(err)
			}
		})
	}
}

// L2-f: the stop file is written without following a link at its name (O_NOFOLLOW); Python's write_text followed it. A link
// planted there fails the stop and the file it points at keeps what it held.
func TestTheStopFileIsNeverWrittenThroughALink(t *testing.T) {
	b, s := askBox(t)
	target := filepath.Join(t.TempDir(), "precious")
	if err := os.WriteFile(target, []byte("keep"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, filepath.Join(b.d1(), "stop-s1")); err != nil {
		t.Fatal(err)
	}
	if _, err := gdtL2Ask(t, s, "s1"); err == nil {
		t.Fatal("the stop was asked through a link")
	}
	if got, _ := os.ReadFile(target); string(got) != "keep" { //nolint:gosec // the test's own file
		t.Fatalf("the stop file wrote through the link: %q", got)
	}
}
