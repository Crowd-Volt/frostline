package redact

import (
	"bytes"
	"math/rand"
	"strings"
	"testing"
	"time"
)

// textCommandAfterQuadratic is textCommandAfter as it was: every occurrence of the command on a line searched the rest of the line for
// its after= again. Kept as the reference the one-pass version must equal.
func textCommandAfterQuadratic(data []byte) []byte {
	if !bytes.Contains(data, []byte(textCommand)) {
		return data
	}
	var out []byte
	at := 0
	for lineStart := 0; lineStart < len(data); {
		lineEnd := bytes.IndexByte(data[lineStart:], '\n')
		if lineEnd < 0 {
			lineEnd = len(data)
		} else {
			lineEnd += lineStart
		}
		line := data[lineStart:lineEnd]
		for searchFrom := 0; ; {
			i := bytes.Index(line[searchFrom:], []byte(textCommand))
			if i < 0 {
				break
			}
			i += searchFrom
			valueAt := afterValue(line, i+len(textCommand))
			if valueAt < 0 {
				searchFrom = i + 1
				continue
			}
			end, tail := len(line), ""
			if q := bytes.Index(line[valueAt:], []byte(" queued_ms=")); q >= 0 {
				end, tail = valueAt+q, " queued_ms="
			}
			out = append(out, data[at:lineStart+valueAt]...)
			out = append(out, Redacted...)
			out = append(out, tail...)
			at = lineStart + end + len(tail)
			searchFrom = end + len(tail)
			if searchFrom > len(line) {
				break
			}
		}
		lineStart = lineEnd + 1
	}
	if out == nil {
		return data
	}
	return append(out, data[at:]...)
}

func TestTextCommandAfterOnePassEqualsTheOldOne(t *testing.T) {
	t.Parallel()
	parts := []string{textCommand, "after=", "after=<nil>", "after=<nil> ", "after=<5 chars>", "after=<5 chars> ", "after=<redacted>", "x", " ", "\n",
		" queued_ms=", "queued_ms=4", "_", "frostline-text-cmd", "a", "=", "<", "xafter=", "-after=z"}
	random := rand.New(rand.NewSource(7)) //nolint:gosec // test data
	for i := range 200_000 {
		var b strings.Builder
		for range random.Intn(14) {
			b.WriteString(parts[random.Intn(len(parts))])
		}
		in := []byte(b.String())
		if got, want := textCommandAfter(bytes.Clone(in)), textCommandAfterQuadratic(bytes.Clone(in)); !bytes.Equal(got, want) {
			t.Fatalf("case %d %q: %q, was %q", i, in, got, want)
		}
	}
}

// B4: no line costs more than a few seconds, whatever it repeats. At head 236e01a5b the first of these took 34 s.
func TestAnyOneMiBLineIsScrubbedInBoundedTime(t *testing.T) { // not parallel: it measures time
	if raceDetector {
		t.Skip("the race detector makes a regular expression ten times slower: the time says nothing")
	}
	for name, unit := range map[string]string{
		"text-cmd after=<nil>": "frostline-text-cmd after=<nil> ", "text-cmd after=<5 chars>": "frostline-text-cmd after=<5 chars> ",
		"text-cmd only": "frostline-text-cmd ", "xtoken=": "xtoken=", "token=a": "token=a ", "Cookie:": "Cookie: ", "://a:b": "://a:b",
		"aBearer": "aBearer xxxxxxxx", "eyJ": "eyJaaaaa.", "BEGIN": "-----BEGIN PRIVATE KEY-----", "BEGIN body": `-----BEGIN PRIVATE KEY-----\nAAAAAAAAAAAAAAAAAAAA `,
		"pin=": "pin=", `\"token\":\"`: `\"token\":\"`, "?key=": "?key=", "authorization: basic ": "authorization: basic ", "/reset/": "/reset/",
		"hooks": "hooks.slack.com/services/", "password%3D": "password%3D", "token=\"": "xtoken=\"", "MII": "MII",
		// a value that is refused must be refused from its first bytes: reading it to its end each time is quadratic
		"token=<": "xtoken=<", "oldpwd=/": "oldpwd=/", "authorization: digest <": "authorization:digest <", "cookie=": "cookie=",
		"token=\"<": "xtoken=\"<",
		// values and cookies longer than Python's shapes read, their marks, and quoted values too long in bytes
		"long token=": "token=" + strings.Repeat("a", 129), "long cookie:": "cookie: " + strings.Repeat("a", 4100),
		"mark": restOfValue, "line mark": restOfLine, "token='é": "token='" + strings.Repeat("é", 65), "aCookie:": "aCookie:",
		"kelvin cookie": "coo\u212aie: ",
	} {
		line := []byte(strings.Repeat(unit, (1<<20)/len(unit)))
		started := time.Now() //nolint:forbidigo // a test of how long a call takes
		Scrub(line, nil, true)
		took := time.Since(started)
		t.Logf("%-24s %v", name, took)
		if took > 4*time.Second {
			t.Errorf("%s: one 1 MiB line took %v", name, took)
		}
		started = time.Now() //nolint:forbidigo // a test of how long a call takes
		JSRedact(string(line[:64<<10]))
		if took = time.Since(started); took > time.Second {
			t.Errorf("%s: JSRedact of 64 KiB took %v", name, took)
		}
	}
}
