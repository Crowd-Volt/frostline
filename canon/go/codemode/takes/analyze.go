package takes

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os/exec"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode/utf8"

	"golang.org/x/sys/unix"

	"frostline/codemode/runjson"
)

const (
	// AnalyzeTimeout is how long `record analyze` may take when the caller names no shorter budget.
	AnalyzeTimeout = 120 * time.Second
	// maxReply bounds the analysis kept from the front's stdout; maxStderr is the tail of its stderr kept for a refusal.
	maxReply  = 32 << 20
	maxStderr = 64 << 10
)

// Analyzed is frostline_region_record.analyzed: `frostline record analyze EXPORT WORDS... --json` run by the kit's front (front,
// see Front) as the caller, its reply. A missing front, a refusal or no answer within timeout is a RegionError (unsupported,
// tracking, timeout). codemode cannot import the front's cli/recordanalyze (archtest outer ring), so the front is started.
func Analyzed(ctx context.Context, front, export string, timeout time.Duration, words ...string) (runjson.Object, error) {
	if unix.Access(front, unix.X_OK) != nil {
		return nil, refuse("unsupported", "the kit's front "+front+" is missing, and the take's moves are read with it (install the kit again: frostline update --from KIT.tar --sha256 HEX, or the install line; a person decides this)")
	}
	bounded, cancel := context.WithTimeout(ctx, max(timeout, 0))
	defer cancel()
	argv := append([]string{"record", "analyze", export}, words...)
	cmd := exec.CommandContext(bounded, front, append(argv, "--json")...) // #nosec G204 -- the kit's own front, with the take's folder
	stdout := &capped{limit: maxReply}
	stderr := &capped{limit: maxStderr, tail: true}
	cmd.Stdout, cmd.Stderr = stdout, stderr
	cmd.WaitDelay = 5 * time.Second
	err := cmd.Run()
	if err != nil && errors.Is(bounded.Err(), context.DeadlineExceeded) && ctx.Err() == nil {
		return nil, refuse("timeout", fmt.Sprintf("record analyze did not answer within %.1f s", timeout.Seconds()))
	}
	var exit *exec.ExitError
	if err != nil && !errors.As(err, &exit) {
		return nil, refuse("tracking", "record analyze did not answer: "+err.Error())
	}
	code := 0
	if exit != nil {
		code = exit.ExitCode()
		if status, ok := exit.Sys().(syscall.WaitStatus); ok && status.Signaled() {
			code = -int(status.Signal())
		}
	}
	reply, _ := strictObject([]byte(lastLine(stdout.buf.String())))
	if code != 0 || reply == nil || !runjson.IsTrue(reply["ok"]) {
		said := ""
		if reply != nil {
			said, _ = reply["message"].(string)
		}
		if said == "" {
			said = lastRunes(strings.TrimSpace(stderr.buf.String()), 400)
		}
		if said == "" {
			said = "exit " + strconv.Itoa(code)
		}
		return nil, refuse("tracking", "record analyze "+strings.Join(words, " ")+": "+said)
	}
	pyFloats(reply)
	return reply, nil
}

// pyFloats rewrites, in place, every float of a decoded JSON value as Python's json.dumps writes it after json.loads (5e-05,
// not 0.00005): the reply is Python's in the run's answer.
func pyFloats(v any) any {
	switch x := v.(type) {
	case json.Number:
		if strings.ContainsAny(string(x), ".eE") {
			if f, err := strconv.ParseFloat(string(x), 64); err == nil {
				return json.Number(pyRepr(f))
			}
		}
	case runjson.Object:
		for k, item := range x {
			x[k] = pyFloats(item)
		}
	case []any:
		for i, item := range x {
			x[i] = pyFloats(item)
		}
	}
	return v
}

// lastLine is the last line of the text stripped (Python's str.strip().splitlines()[-1]), or "".
func lastLine(text string) string {
	text = strings.TrimSpace(text)
	if i := strings.LastIndexFunc(text, func(r rune) bool {
		return r == '\n' || r == '\r' || r == '\v' || r == '\f' || r == 0x1c || r == 0x1d || r == 0x1e || r == 0x85 ||
			r == 0x2028 || r == 0x2029
	}); i >= 0 {
		_, size := utf8.DecodeRuneInString(text[i:])
		return text[i+size:]
	}
	return text
}

// lastRunes is the last n characters of text.
func lastRunes(text string, n int) string {
	runes := []rune(text)
	return string(runes[max(0, len(runes)-n):])
}

// strictObject decodes one JSON object and nothing after it (json.loads), its numbers kept as json.Number.
func strictObject(data []byte) (runjson.Object, error) {
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.UseNumber()
	var v any
	if err := decoder.Decode(&v); err != nil {
		return nil, err
	}
	if _, err := decoder.Token(); !errors.Is(err, io.EOF) {
		return nil, errors.New("extra data")
	}
	o, ok := v.(runjson.Object)
	if !ok {
		return nil, errors.New("not an object")
	}
	return o, nil
}

// capped keeps at most limit bytes of what is written: the first ones, or with tail the last ones.
type capped struct {
	buf   bytes.Buffer
	limit int
	tail  bool
}

func (c *capped) Write(p []byte) (int, error) {
	switch {
	case c.tail:
		c.buf.Write(p)
		if over := c.buf.Len() - c.limit; over > 0 {
			c.buf.Next(over)
		}
	case c.buf.Len() < c.limit:
		c.buf.Write(p[:min(len(p), c.limit-c.buf.Len())])
	}
	return len(p), nil
}
