package logs

import (
	"encoding/json"
	"frostline/domain/domaintest"
	"regexp"
	"strings"
	"testing"

	"frostline/domain/redact"
)

// REVIEW-1770's probes of the read paths. Each one returned key material or part of a secret at head 236e01a5b.

const marker = "Zq9SECRETx7Kp2Lm4Nw"

// The last body line of a real key is often shorter than the 16 characters Python took for key text.
var keyLines = []string{
	"-----BEGIN RSA PRIVATE KEY-----",
	"MIIEowIBAAKCAQEA7m3xZq9SECRETx7Kp2Lm4NwAbCdEfGhIjKlMnOpQrStUvWxYz",
	"q1W2e3R4t5Y6u7I8o9P0aSdFgHjKlZxCvBnM1234567890abcdefABCDEFGHIJKL",
	"Q0FBQUE9",
	"-----END RSA PRIVATE KEY-----",
}

var keyMaterial = []string{"MIIEowIB", "q1W2e3R4", "Q0FBQUE9"}

func plainScrub(b []byte) []byte { return redact.Scrub(b, nil, false) }

func noKey(t *testing.T, name string, out []string) {
	t.Helper()
	joined := strings.Join(out, "\n")
	for _, secret := range keyMaterial {
		if strings.Contains(joined, secret) {
			t.Errorf("%s returned key text: %q", name, out)
			return
		}
	}
}

func logOf(lines ...string) memFile { return memFile(strings.Join(lines, "\n") + "\n") }

func keyLog(before, key []string, after ...string) memFile {
	lines := append(append(append([]string{}, before...), key...), after...)
	return logOf(lines...)
}

var keyPatterns = []string{``, `^[A-Za-z0-9+/=]{16,}$`, `SECRET`, `[0-9]`, `Q0FB`, `.`, `redacted`}

func rx(pattern string) *regexp.Regexp {
	if pattern == "" {
		return nil
	}
	return regexp.MustCompile(pattern)
}

// B1: every shape of live read of a log that holds a key: whole, with the BEGIN line before the --tail window, still being
// written, and a window or a cursor that starts inside the block.
func TestReviewLiveReadsNeverReturnKeyLines(t *testing.T) {
	t.Parallel()
	whole := keyLog([]string{"app start"}, keyLines, "app done")
	writing := keyLog([]string{"app start"}, keyLines[:4])
	cutShort := keyLog([]string{"app start"}, keyLines[:3])
	interleaved := keyLog([]string{"app start"}, keyLines[:3], "frostline-tick 1")
	for name, f := range map[string]memFile{"whole": whole, "being written": writing, "no short line yet": cutShort, "then a runtime line": interleaved} {
		for _, pattern := range keyPatterns {
			for tail := int64(0); tail <= 8; tail++ {
				got, err := ReadLive(f, f.Size(), &Live{Tail: tail, Grep: rx(pattern), Scrub: plainScrub, Level: -1})
				if err != nil {
					t.Fatal(err)
				}
				noKey(t, name+" tail "+string(rune('0'+tail))+" grep "+pattern, got.Text)
			}
			// a cursor at the start of every line of the block, and in the middle of each
			for at := int64(0); at < f.Size(); at++ {
				cursor := at
				got, err := ReadLive(f, f.Size(), &Live{Cursor: &cursor, Grep: rx(pattern), Scrub: plainScrub, Level: -1})
				if err != nil {
					t.Fatal(err)
				}
				noKey(t, name+" cursor grep "+pattern, got.Text)
				if t.Failed() {
					return
				}
			}
		}
	}
}

// The view without --tail or --cursor is the last window: one that starts inside a block that has no END yet hides it too.
func TestReviewAWindowThatStartsInsideAKeyHidesIt(t *testing.T) {
	t.Parallel()
	body := strings.Repeat("q1W2e3R4t5Y6u7I8o9P0aSdFgHjKlZxCvBnM1234567890abcdefABCDEFGHIJKL\n", 8)
	f := memFile("-----BEGIN RSA PRIVATE KEY-----\n" + strings.Repeat(body, (Window/len(body))+1) + "Q0FBQUE9\n")
	if _, start, _, err := WindowRead(f, f.Size(), nil, Window); err != nil || start == 0 {
		t.Skipf("the window holds the whole file: %d, %v", start, err)
	}
	got, err := ReadLive(f, f.Size(), &Live{Scrub: plainScrub, Level: -1})
	if err != nil {
		t.Fatal(err)
	}
	if len(got.Text) > 1 {
		t.Fatalf("%d lines, the last %q", len(got.Text), got.Text[len(got.Text)-1])
	}
	noKey(t, "window inside a block", got.Text)
}

// S4 and S5 on the run path.
func TestReviewRunReadsNeverReturnKeyLines(t *testing.T) {
	t.Parallel()
	whole := keyLog([]string{"app start"}, keyLines, "app done")
	writing := keyLog([]string{"app start"}, keyLines[:4])
	endOnly := keyLog([]string{"app start: x"}, keyLines[1:], "app done")
	pgp := keyLog([]string{"app start"}, []string{"-----BEGIN PGP PRIVATE KEY BLOCK-----", "Version: GnuPG v2", "", keyLines[1], keyLines[2], "Q0FBQUE9", "=Ab3d", "-----END PGP PRIVATE KEY BLOCK-----"}, "app done")
	for name, f := range map[string]memFile{"whole": whole, "being written": writing, "end only": endOnly, "pgp": pgp} {
		for _, pattern := range keyPatterns {
			for n := int64(1); n <= 8; n++ {
				for _, read := range []*RunRead{{Tail: n, Grep: rx(pattern), Scrub: plainScrub}, {Head: n, Grep: rx(pattern), Scrub: plainScrub}} {
					if name == "end only" && read.Head != 0 && read.Head < 4 {
						continue // a read from the start that stops before the END line cannot know the lines are a key's
					}
					got, err := ReadRun(f, read)
					if err != nil {
						t.Fatal(err)
					}
					noKey(t, name+" run grep "+pattern, got.Lines)
					if t.Failed() {
						return
					}
				}
			}
		}
	}
	got, err := ReadRun(whole, &RunRead{Scrub: plainScrub})
	if err != nil || strings.Join(got.Lines, "|") != "app start|<redacted>|app done" {
		t.Errorf("the whole log reads %q, %v", got.Lines, err)
	}
}

// A line that only looks like key text (one word, no block before it) is still a line of the log.
func TestReviewOrdinaryWordLinesStayWhenNoKeyIsBefore(t *testing.T) {
	t.Parallel()
	f := logOf("boot: ok", "ready", "", "42", "Q0FBQUE9", "done")
	for tail := int64(0); tail <= 6; tail++ {
		got, err := ReadLive(f, f.Size(), &Live{Tail: tail, Scrub: plainScrub, Level: -1})
		if err != nil {
			t.Fatal(err)
		}
		want := []string{"boot: ok", "ready", "", "42", "Q0FBQUE9", "done"}
		if tail > 0 && int(tail) < len(want) {
			want = want[len(want)-int(tail):]
		}
		if strings.Join(got.Text, "|") != strings.Join(want, "|") {
			t.Errorf("tail %d: %q, want %q", tail, got.Text, want)
		}
	}
	got, err := ReadRun(f, &RunRead{Scrub: plainScrub})
	if err != nil || len(got.Lines) != 5 { // the empty line is no line of a run read
		t.Errorf("run read %q, %v", got.Lines, err)
	}
}

func fieldText(l *Line, key string) string {
	raw, _ := l.field(key)
	var s string
	_ = json.Unmarshal(raw, &s)
	return s
}

// cutSecrets are secrets and the shortest start of each that shows something of it.
var cutSecrets = map[string]struct{ before, secret string }{
	"64-hex blob":      {" ", strings.Repeat("a3f1", 16)},
	"Bearer token":     {" Bearer ", marker},
	"token= value":     {" token=", marker},
	"ghp_ token":       {" ", "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"},
	"signature= value": {" signature=", marker},
	"AWS key":          {" ", "AKIAIOSFODNN7EXAMPLE"},
	"URL credentials":  {" https://bob:", marker + "@host.example.com/"},
	"known secret":     {" ", "known-fixture-secret-value"},
}

var knownSecrets = [][]byte{[]byte("known-fixture-secret-value")}

func filler(n int) string { return strings.Repeat("ab ", n/3+1)[:n] }

func noPart(t *testing.T, name, shown, secret string) {
	t.Helper()
	body := strings.TrimPrefix(secret, "ghp_")
	body = strings.TrimPrefix(body, "AKIA")
	for n := 4; n <= 6; n++ {
		if len(body) >= n && strings.Contains(shown, body[:n]) {
			t.Errorf("%s shows the start of the secret: ...%q", name, shown[max(0, len(shown)-60):])
			return
		}
	}
}

// B2: a console message is scrubbed before it is cut, wherever the cut falls in the secret; the component stack too.
func TestReviewConsoleTextIsScrubbedBeforeItIsCut(t *testing.T) {
	domaintest.NoneStarted(t)
	for name, c := range cutSecrets {
		for _, limit := range []int{messageMax, componentMax} {
			for inside := 1; inside < len(c.before)+len(c.secret); inside += 3 {
				msg := filler(limit-inside) + c.before + c.secret
				row := &Row{Kind: json.RawMessage(`"rctlog"`)}
				row.Message, _ = json.Marshal(msg)
				key := "message"
				if limit == componentMax {
					row.Component, key = row.Message, "component_stack"
				}
				noPart(t, name+" across the "+key+" cut", fieldText(JSLine(row, knownSecrets), key), c.secret)
				if t.Failed() {
					return
				}
			}
		}
		// far beyond what is scrubbed whole: the cut of the input must not leave a part either
		if name != "known secret" && name != "AWS key" {
			continue
		}
		msg := strings.Repeat("token=abcdefgh12 ", ScrubMax/17-2) + c.before + c.secret + strings.Repeat(" z", 4000)
		for pad := 0; pad < 80; pad += 29 {
			noPart(t, name+" across the scrub bound", fieldText(JSLine(&Row{Message: mustJSON(strings.Repeat("x", pad) + msg)}, knownSecrets), "message"), c.secret)
		}
	}
}

func mustJSON(v any) json.RawMessage { raw, _ := json.Marshal(v); return raw }

// B2: the live native read cuts a line at LiveLineMax after it scrubs it.
func TestReviewTheLiveLineCutLeavesNoPartOfASecret(t *testing.T) {
	domaintest.NoneStarted(t)
	// every shape of cut, with the secrets whose half is read by no shape (a 1 MiB line costs the race detector seconds)
	for _, name := range []string{"Bearer token", "AWS key", "URL credentials"} {
		c := cutSecrets[name]
		scrub := func(b []byte) []byte { return redact.Scrub(b, knownSecrets, false) }
		for i, inside := range []int{len(c.before) + 5, len(c.before) + len(c.secret) - 2} {
			line := strings.Repeat("x", LiveLineMax-inside-1) + " " + c.before + c.secret + " tail"
			f := logOf("start", line, "end")
			reads := []*Live{{Tail: 5, Scrub: scrub, Level: -1}}
			if i == 0 && name == "AWS key" {
				reads = append(reads, &Live{Cursor: new(int64), Scrub: scrub, Level: -1})
			}
			for _, read := range reads {
				got, err := ReadLive(f, f.Size(), read)
				if err != nil {
					t.Fatal(err)
				}
				for _, l := range got.Text {
					if len(l) > LiveLineMax {
						t.Errorf("a line of %d bytes", len(l))
					}
					if len(l) > 1000 {
						noPart(t, name+" across the live cut", l[len(l)-200:], c.secret)
					}
				}
			}
		}
		// a line longer than what is scrubbed, whose redactions shrink it, so the end of the scrubbed text is the end of the read
		many := strings.Repeat("password="+strings.Repeat("p", 100)+" ", 200)
		for pad := 0; pad < 64 && name == "AWS key"; pad += 23 {
			head := many + strings.Repeat("y", LiveLineMax+redact.CutMargin-len(many)-pad)
			f := logOf(head + c.before + c.secret + strings.Repeat(" w", 100))
			got, err := ReadLive(f, f.Size(), &Live{Tail: 5, Scrub: scrub, Level: -1})
			if err != nil {
				t.Fatal(err)
			}
			for _, l := range got.Text {
				noPart(t, name+" at the read bound", l[max(0, len(l)-300):], c.secret)
			}
		}
		if t.Failed() {
			return
		}
	}
}

// B4: the deadline is asked before every line, so the read does no more than one line's work past it.
func TestReviewTheDeadlineIsCheckedForEveryLine(t *testing.T) {
	t.Parallel()
	var lines []string
	for range 256 {
		lines = append(lines, "line: "+strings.Repeat("z", 100))
	}
	f := logOf(lines...)
	for name, read := range map[string]*Live{
		"tail": {Tail: 1000}, "tail grep": {Tail: 1000, Grep: rx("zz")}, "window": {}, "cursor grep": {Cursor: new(int64), Grep: rx("zz")},
		"js tail": {Tail: 1000, JS: true}, "js window": {JS: true},
	} {
		scrubbed, asked := 0, 0
		if !read.JS {
			read.Scrub = func(b []byte) []byte { scrubbed++; return b }
		}
		read.Level, read.Over = -1, func() bool { asked++; return asked > 3 }
		got, err := ReadLive(f, f.Size(), read)
		if err != nil {
			t.Fatal(err)
		}
		if !got.Truncated || scrubbed > 3 || asked < 4 {
			t.Errorf("%s: truncated %v after %d lines scrubbed, asked %d times", name, got.Truncated, scrubbed, asked)
		}
	}
	for name, read := range map[string]*RunRead{"run tail": {Tail: 1000}, "run grep": {Grep: rx("zz")}, "run head": {Head: 1000}} {
		scrubbed, asked := 0, 0
		read.Scrub = func(b []byte) []byte { scrubbed++; return b }
		read.Over = func() bool { asked++; return asked > 3 }
		got, err := ReadRun(f, read)
		if err != nil {
			t.Fatal(err)
		}
		if !got.Cut || scrubbed > 4 {
			t.Errorf("%s: cut %v after %d lines scrubbed", name, got.Cut, scrubbed)
		}
	}
}

// B4: each line a read returns is scrubbed once.
func TestReviewEachLineIsScrubbedOnce(t *testing.T) {
	t.Parallel()
	f := logOf("a: 1", "b: 2", "c: 3")
	for name, read := range map[string]*Live{"tail": {Tail: 10}, "window": {}, "tail grep": {Tail: 10, Grep: rx(":")}} {
		n := 0
		read.Scrub, read.Level = func(b []byte) []byte { n++; return b }, -1
		if _, err := ReadLive(f, f.Size(), read); err != nil || n != 3 {
			t.Errorf("live %s: %d scrubs of 3 lines, %v", name, n, err)
		}
	}
	n := 0
	if _, err := ReadRun(f, &RunRead{Scrub: func(b []byte) []byte { n++; return b }}); err != nil || n != 3 {
		t.Errorf("run: %d scrubs of 3 lines, %v", n, err)
	}
}

// B4: a pattern sees at most the first ScrubMax bytes of a live line, so one match is bounded work.
func TestReviewGrepSeesABoundedLine(t *testing.T) {
	t.Parallel()
	f := logOf(strings.Repeat("a ", ScrubMax) + "needle-far-out")
	for _, read := range []*Live{{Tail: 5}, {}} {
		read.Grep, read.Level = rx("needle-far-out"), -1
		got, err := ReadLive(f, f.Size(), read)
		if err != nil || len(got.Text) != 0 {
			t.Errorf("tail %d: %d lines, %v", read.Tail, len(got.Text), err)
		}
	}
}

// S1: a cursor in the middle of a line starts at the next line, and says where it started.
func TestReviewACursorStartsAtALineStart(t *testing.T) {
	t.Parallel()
	content := "boot\nAuthorization: Bearer " + marker + "\npassword=" + marker + "\nCookie: sid=" + marker + "\nlast\n"
	f := memFile(content)
	for _, anchor := range []string{"Bearer ", "password=", "sid="} {
		at := int64(strings.Index(content, anchor) + len(anchor))
		got, err := ReadLive(f, f.Size(), &Live{Cursor: &at, Scrub: plainScrub, Level: -1})
		if err != nil {
			t.Fatal(err)
		}
		next := at + int64(strings.IndexByte(content[at:], '\n')) + 1
		if strings.Contains(strings.Join(got.Text, "\n"), marker) || got.Start != next || got.End != f.Size() {
			t.Errorf("cursor after %q: start %d (want %d), end %d, lines %q", anchor, got.Start, next, got.End, got.Text)
		}
	}
	for _, at := range []int64{0, 5, f.Size()} { // a line start is left where it is
		cursor := at
		got, err := ReadLive(f, f.Size(), &Live{Cursor: &cursor, Scrub: plainScrub, Level: -1})
		if err != nil || got.Start != at {
			t.Errorf("cursor %d: start %d, %v", at, got.Start, err)
		}
	}
	// the middle of a line that is still being written: nothing yet, and the cursor does not move past it
	g := memFile("boot\npassword=" + marker)
	at := int64(14)
	got, err := ReadLive(g, g.Size(), &Live{Cursor: &at, Scrub: plainScrub, Level: -1})
	if err != nil || len(got.Text) != 0 || got.End != at {
		t.Errorf("inside the last line: %q, end %d, %v", got.Text, got.End, err)
	}
	// a window that holds no line start has no line
	h := memFile(strings.Repeat("v", 500) + "\rpassword " + marker)
	lines, _, _, err := WindowRead(h, h.Size(), nil, 200)
	if err != nil || len(lines) != 0 {
		t.Errorf("a window inside one line: %q, %v", lines, err)
	}
}

// S2: every field of a live console row goes through the whole scrubber.
func TestReviewEveryConsoleFieldIsScrubbed(t *testing.T) {
	t.Parallel()
	// fake tokens of the shapes the scrubber knows
	const aws, google, slack = "AKIA" + "IOSFODNN7EXAMPLE", "AIza" + "SyA-1234567890abcdefghijklmnopqrstu", "xoxb-" + "1234567890-abcdefghij" //nolint:gosec // fake
	secrets := []string{aws, google, slack, "known-fixture-secret-value", "bob.smith@gmail.com", marker}
	message := "keys " + aws + " " + google + " " + slack + " known-fixture-secret-value bob.smith@gmail.com https://alice:" + marker + "@db.example.com/x"
	cmd := "frostline-text-cmd n=3 after=" + marker + " queued_ms=4"
	row := &Row{
		T: mustJSON("at " + aws), Kind: mustJSON("kind " + aws), Level: mustJSON(1), Message: mustJSON(message + "\n" + cmd),
		Name:      mustJSON("Error " + message),
		Component: mustJSON(message),
		Stack: mustJSON([]map[string]any{{"methodName": message, "file": "http://x/" + aws, "lineNumber": slack, "column": google},
			{"methodName": cmd}}),
	}
	raw, err := json.Marshal(JSLine(row, knownSecrets))
	if err != nil {
		t.Fatal(err)
	}
	for _, secret := range secrets {
		if strings.Contains(string(raw), secret) {
			t.Errorf("%s survives: %s", secret, raw)
		}
	}
	for _, shaped := range []any{map[string]any{"first": aws}, []any{slack}} {
		odd := &Row{Name: mustJSON(shaped), Kind: mustJSON(shaped), T: mustJSON(shaped)}
		raw, _ = json.Marshal(JSLine(odd, nil))
		if strings.Contains(string(raw), aws) || strings.Contains(string(raw), slack) {
			t.Errorf("a name that is no string survives: %s", raw)
		}
	}
	// a key block in one console message
	row = &Row{Message: mustJSON("key:\n" + strings.Join(keyLines[:4], "\n"))}
	noKey(t, "a console message with an unfinished key", []string{fieldText(JSLine(row, nil), "message")})
}

// A key still being written with another thread's line in its middle: the lines after the interruption are no more the log's own
// than those before it, in a read that stops before it reaches the BEGIN line too.
func TestReviewAnInterruptedUnfinishedKeyStaysHidden(t *testing.T) {
	t.Parallel()
	f := keyLog([]string{"app start"}, keyLines[:2], "NSLog: another thread: here", keyLines[2], keyLines[1])
	secrets := func(t *testing.T, name string, out []string) {
		t.Helper()
		if joined := strings.Join(out, "\n"); strings.Contains(joined, "q1W2e3R4") || strings.Contains(joined, "MIIEowIB") {
			t.Errorf("%s returned key text: %q", name, out)
		}
	}
	for _, pattern := range keyPatterns {
		for n := int64(0); n <= 7; n++ {
			got, err := ReadLive(f, f.Size(), &Live{Tail: n, Grep: rx(pattern), Scrub: plainScrub, Level: -1})
			if err != nil {
				t.Fatal(err)
			}
			secrets(t, "live "+pattern, got.Text)
			run, err := ReadRun(f, &RunRead{Tail: n, Grep: rx(pattern), Scrub: plainScrub})
			if err != nil {
				t.Fatal(err)
			}
			secrets(t, "run "+pattern, run.Lines)
		}
		for at := int64(0); at < f.Size(); at++ {
			cursor := at
			got, err := ReadLive(f, f.Size(), &Live{Cursor: &cursor, Grep: rx(pattern), Scrub: plainScrub, Level: -1})
			if err != nil {
				t.Fatal(err)
			}
			secrets(t, "cursor "+pattern, got.Text)
		}
		if t.Failed() {
			return
		}
	}
}

// A line is scrubbed whole in every view: what Python's splitlines breaks at inside it (a vertical tab, a form feed, a bare \r,
// U+2028) must not part a value from what names it. (Found by the lab 6 re-run: the window view split "Bearer\vTOKEN".)
func TestReviewNoViewPartsAValueFromItsName(t *testing.T) {
	t.Parallel()
	for _, separator := range []string{"\v", "\f", "\r", "\x1c", "\u0085", "\u2028", "\u2029"} {
		f := logOf("start", "Bearer"+separator+marker, "end")
		zero := int64(0)
		for name, read := range map[string]*Live{"window": {}, "cursor": {Cursor: &zero}, "tail": {Tail: 10}, "window grep": {Grep: rx("Zq9")}} {
			read.Scrub, read.Level = plainScrub, -1
			got, err := ReadLive(f, f.Size(), read)
			if err != nil {
				t.Fatal(err)
			}
			// a separator the shape does not read as space leaves the two apart in the log itself: as Python, in every view
			if separator == "\v" || separator == "\f" || separator == "\r" {
				if strings.Contains(strings.Join(got.Text, "\n"), marker) {
					t.Errorf("%s after Bearer%q: %q", name, separator, got.Text)
				}
			}
		}
	}
	// a log with \r\n endings reads without the \r in the window view, as before
	got, err := ReadLive(logOf("a\r", "b\r"), 6, &Live{Scrub: plainScrub, Level: -1})
	if err != nil || strings.Join(got.Text, "|") != "a|b" {
		t.Errorf("CRLF: %q, %v", got.Text, err)
	}
}
