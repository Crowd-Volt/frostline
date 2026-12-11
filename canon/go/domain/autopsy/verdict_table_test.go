package autopsy

import (
	"bytes"
	"strings"
	"testing"
	"time"
)

// SEC-2608 F3: every single-line pattern a verdict is made from gives that verdict wherever the line is in stderr.log and however
// long it is, or `unknown` with the cut that says where the scan stopped: in a short log, in a long log's sampled middle and in its
// tail window, and padded past maxLineBytes (8 KiB) and past the stream's buffer (64 KiB). Never `ok` (F1: a long fatal line was
// dropped with no cut; F2: a verdict line that was no mark was not read in the middle).
func TestEveryVerdictLineGivesItsVerdictOrACutWhereverItIs(t *testing.T) {
	t.Parallel()
	lines := []string{
		"Terminating app due to uncaught exception 'NSInvalidArgumentException', reason: 'x'",
		"Fatal error: Unexpectedly found nil while unwrapping an Optional value",
		"Assertion failed: (count > 0), function pop, file a.c, line 7.",
		"libc++abi: terminating due to uncaught exception of type facebook::jsi::JSError: Value is undefined",
		"BUG IN CLIENT OF LIBDISPATCH: dispatch_sync called on queue already owned by current thread",
		"Disconnect with invalid receive port",
		"Invalid wlh state",
		"EXC_BAD_ACCESS (SIGSEGV) at 0x10",
		"Unhandled JS Exception: TypeError: undefined is not an object",
		"RCTRedBox Error: Invariant Violation: x",
		"darling: native-fault tid=11 signal=11 code=1 pc=0x1000 lr=0x2000",
		"darling: exit-trace status=134 tid=11 pc=0x1000",
		"frostline-abort pid=7 caller=libc++abi.dylib+0x147d0 frames=hermesvm+0x1a094",
		"linux-display fatal display-init=3",
		"input plan p1 timed out after 30 s",
		"SIG9 t=1.5 sender_pid=1 sender_tid=1 sender_comm=frostline target_pid=7 target_comm=DisplayHost code=-2",
	}
	const long = maxFileBytes + 300_000 // streamed, with a middle of about 300 KB between its head and tail windows
	filler := strings.Repeat(strings.Repeat("f", 99)+"\n", long/100+3000)
	analyze := func(size, at int64, line string) (string, bool) {
		log := []byte(filler[:at] + line + "\n" + filler[:size-at-int64(len(line))-1])
		now := time.Unix(0, 0)
		out := Analyze(&Source{Run: memLog(log), Session: NewObj("state", "ended"), Name: "r"},
			Options{Now: func() time.Time { return now }, Seconds: 60})
		_, cut := out.Get("scan_cut").(*Obj)
		return out.Obj("verdict").Str("kind"), cut
	}
	places := []struct {
		name     string
		size, at int64
	}{ // each at a line's start
		{"in a long log's middle", long, headSliceBytes/100*100 + 100_000},
		{"in a long log's tail window", long, (long - 100_000) / 100 * 100},
		{"in a short log", 20_000, 1_000},
	}
	pads := []struct{ name, before, after string }{
		{"alone", "", ""},
		{"padded past 8 KiB", "", " " + strings.Repeat("x", maxLineBytes+1000)},
		{"padded past 64 KiB", "", " " + strings.Repeat("x", streamBufBytes+6000)},
		// SEC-2608-delta D1: a mark across the stream's 64 KiB chunks, and one after a progress bar's \r frames on the same line
		{"across the 64 KiB chunk edge", strings.Repeat("x", streamBufBytes-6), ""},
		{"after 72 KB of \\r progress frames", strings.Repeat("progress 42%   [=====>              ] 1234/5678 files\r", 1340), ""},
		{"in a middle chunk of a 210 KB line", strings.Repeat("progress 42%   [=====>              ] 1234/5678 files\r", 2600),
			" " + strings.Repeat("x", streamBufBytes+6000)},
	}
	for _, text := range lines {
		t.Run(text[:min(len(text), 24)], func(t *testing.T) {
			t.Parallel()
			want, cut := analyze(20_000, 1_000, text)
			if want == "ok" || want == "unknown" || cut {
				t.Fatalf("%q alone in a short log: %s (cut %v), want the verdict it is made for", text, want, cut)
			}
			for _, p := range places {
				for _, pad := range pads {
					if pad.before != "" && strings.HasPrefix(text, "SIG") {
						continue // a sigtrace header is one only at a line's start
					}
					line := pad.before + text + pad.after
					size := p.size
					if size < maxFileBytes {
						size += int64(len(line))
					}
					size = max(size, p.at+int64(len(line))+1000) // a tail-window line longer than the room left: the log grows
					if got, cut := analyze(size, p.at, line); got != want && (got != "unknown" || !cut) {
						t.Errorf("%s, %s: %s (cut %v), want %s or unknown with a cut", p.name, pad.name, got, cut, want)
					}
				}
			}
		})
	}
}

// memLog is a run folder of one stderr.log held in memory.
type memLog []byte

type memFile struct{ *bytes.Reader }

func (m memFile) Size() int64      { return m.Reader.Size() }
func (m memFile) ModTime() float64 { return 0 }
func (m memFile) Close() error     { return nil }

func (memLog) Label() string    { return "" }
func (memLog) Identity() string { return "mem" }
func (memLog) Dir(rel string) ([]Entry, bool) {
	return []Entry{{Name: "stderr.log", Regular: true}}, rel == ""
}
func (m memLog) Open(rel string) (File, Refusal) {
	if rel != "stderr.log" {
		return nil, Refusal{}
	}
	return memFile{bytes.NewReader(m)}, Refusal{}
}
