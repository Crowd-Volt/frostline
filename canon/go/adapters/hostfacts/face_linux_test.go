package hostfacts

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/ports"
)

// The display host writes the status line, and the guest can write any file in its frames folder: only the exact shape is an answer.
func TestFaceStatusReadsOnlyTheHostsExactLine(t *testing.T) {
	t.Parallel()
	good, seq, ok := parseFaceStatus("seq=1796907538817000000 outcome=not-asked enrolled=1 asking=0")
	if !ok || seq != 1796907538817000000 || good != (ports.FaceState{Outcome: "not-asked", Enrolled: true}) {
		t.Fatalf("good line: %+v %d %v", good, seq, ok)
	}
	if up, _, ok := parseFaceStatus("seq=7 outcome=done enrolled=0 asking=1"); !ok || up != (ports.FaceState{Outcome: "done", Asking: true}) {
		t.Fatalf("asking: %+v %v", up, ok)
	}
	for _, line := range []string{
		"", "seq=7 outcome=done enrolled=1", "seq=7 outcome=Done enrolled=1 asking=0", "seq=07 outcome=done enrolled=1 asking=0", "seq=+7 outcome=done enrolled=1 asking=0",
		"seq=7 outcome=done enrolled=2 asking=0", "seq=7 outcome=done enrolled=1 asking=", "seq=7 outcome=done enrolled=true asking=0", "seq=7 outcome=done asking=0 enrolled=1",
		"seq=7  outcome=done enrolled=1 asking=0", "seq=7\toutcome=done enrolled=1 asking=0", "seq=7 outcome=done enrolled=1 asking=0 ", "seq=7 outcome=done enrolled=1 asking=0\r",
		"seq=7 outcome=do\x1bne enrolled=1 asking=0", "seq=7 outcome=done enrolled=1 asking=0 extra=1", "seq=7 outcome=" + strings.Repeat("a", 40) + " enrolled=1 asking=0",
	} {
		if got, _, ok := parseFaceStatus(line); ok {
			t.Errorf("%q read as %+v", line, got)
		}
	}
}

// fakeFaceHost answers in frames as the display host does, until the test ends: each answer is the next of states, the last repeated, and a
// sheet that is up or gone with it is written first. The words it read go on the channel it returns.
func fakeFaceHost(t *testing.T, frames string, states ...ports.FaceState) <-chan string {
	t.Helper()
	words := make(chan string, 32)
	put := func(name, text string) {
		tmp := filepath.Join(frames, "."+name+".tmp")
		if os.WriteFile(tmp, []byte(text), 0o600) == nil {
			_ = os.Rename(tmp, filepath.Join(frames, name))
		}
	}
	bit := map[bool]int{true: 1}
	plantOnEachRequest(t, frames, faceRequestFile, func(seq string) {
		raw, _ := os.ReadFile(filepath.Join(frames, faceRequestFile)) //nolint:gosec // a test folder
		words <- strings.TrimSpace(strings.TrimPrefix(string(raw), seq))
		state := states[0]
		if len(states) > 1 {
			states = states[1:]
		}
		put(faceStatusFile, fmt.Sprintf("seq=%s outcome=%s enrolled=%d asking=%d\n", seq, state.Outcome, bit[state.Enrolled], bit[state.Asking]))
	})
	return words
}

func sheet(t *testing.T, frames string, up bool) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(frames, sheetFile), fmt.Appendf(nil, `{"service":"com.apple.LocalAuthenticationUIService","up":%v}`, up), 0o600); err != nil {
		t.Error(err)
	}
}

// A match waits for the sheet, is shown to it, and is over when the sheet has gone; a no-match leaves the sheet up. The last request's answer
// is still in the folder and is not taken.
func TestAFaceIsShownToTheSheetThatAsks(t *testing.T) {
	t.Parallel()
	enrolled := ports.FaceState{Outcome: "done", Enrolled: true}
	asking := ports.FaceState{Outcome: "done", Enrolled: true, Asking: true}
	for word, want := range map[string]ports.FaceState{"match": enrolled, "no-match": asking} {
		dir, frames := sceneFrames(t)
		if err := os.WriteFile(filepath.Join(frames, faceStatusFile), []byte("seq=7 outcome=failed enrolled=0 asking=0\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		words := fakeFaceHost(t, frames, enrolled, asking)
		go func() {
			if first := <-words; first != "status" {
				t.Errorf("%s: first asked %q", word, first)
			}
			sheet(t, frames, true)
			if second := <-words; second != word {
				t.Errorf("%s: then asked %q", word, second)
			}
			sheet(t, frames, word != "match")
		}()
		if state, err := showFace(t.Context(), dir, word, 5*time.Second, 5*time.Second); err != nil || state != want {
			t.Errorf("%s: %+v %v", word, state, err)
		}
	}
}

// Another sheet of iOS's own is not the one that asks for a face.
func TestOnlyFaceIDsSheetAsksForAFace(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	sheet(t, frames, true)
	if !faceSheetUp(t.Context(), dir) {
		t.Error("Face ID's sheet is not seen")
	}
	if err := os.WriteFile(filepath.Join(frames, sheetFile), []byte(`{"service":"com.example.Sheet","up":true}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if faceSheetUp(t.Context(), dir) {
		t.Error("another sheet is taken for Face ID's")
	}
}

// Nobody asks, or nobody is enrolled: no face is shown.
func TestAFaceNobodyAsksForIsNotShown(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	words := fakeFaceHost(t, frames, ports.FaceState{Outcome: "done", Enrolled: true})
	if state, err := showFace(t.Context(), dir, "match", 50*time.Millisecond, 5*time.Second); err != nil || state.Outcome != "not-asked" || !state.Enrolled || len(words) != 1 {
		t.Errorf("nobody asks: %+v %v, %d requests", state, err, len(words))
	}
	dir, frames = sceneFrames(t)
	words = fakeFaceHost(t, frames, ports.FaceState{Outcome: "done"})
	began := time.Now()
	if state, err := showFace(t.Context(), dir, "no-match", time.Minute, 5*time.Second); err != nil || state.Outcome != "not-asked" || len(words) != 1 || time.Since(began) > 30*time.Second {
		t.Errorf("nobody enrolled: %+v %v, %d requests", state, err, len(words))
	}
}
