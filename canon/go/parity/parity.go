// Package parity compares recorded and replayed CLI observations.
package parity

import (
	"bytes"
	"encoding/json"
	"fmt"
	"reflect"
	"regexp"
	"slices"
)

// Artifact holds the metadata and optional bytes of an observed file.
type Artifact struct {
	SHA256 string
	Bytes  []byte
	Size   int64
	Mode   int
}

// Receipt is the outcome of an input plan reported by the device.
type Receipt struct {
	Status string
	Errno  int
}

// Result is the observable outcome of a CLI call.
type Result struct {
	Files    map[string]Artifact
	Records  map[string]Artifact
	Scratch  string
	Device   DeviceID
	Receipts []Receipt
	Stdout   []byte
	Stderr   []byte
	Removed  []string
	Exit     int
}

// DeviceID identifies the replay device.
type DeviceID string

// Verb names the CLI command under test.
type Verb string

// CaseName identifies a scenario for a verb.
type CaseName string

// Case contains the request, observed output and raw evidence for a scenario.
type Case struct {
	Env    map[string]string
	Inputs map[string]Artifact
	Verb   Verb
	Name   CaseName
	Trace  json.RawMessage
	Argv   []string
	Stdin  []byte
	Result Result
	TTY    bool
}

// Mask declares the volatile portion of a stream and why it varies.
type Mask struct {
	Stream  string
	Pattern string
	Reason  string
}

type streams struct {
	stdout, stderr []byte
}

func normalize(result *Result, masks []Mask) (streams, error) {
	output := streams{stdout: result.Stdout, stderr: result.Stderr}
	for _, mask := range masks {
		if mask.Reason == "" || mask.Pattern == "" {
			return streams{}, fmt.Errorf("mask requires a pattern and reason")
		}
		stream := &output.stdout
		switch mask.Stream {
		case "stdout":
		case "stderr":
			stream = &output.stderr
		default:
			return streams{}, fmt.Errorf("unknown mask stream %q", mask.Stream)
		}
		pattern := mask.Pattern
		for marker, value := range map[string]string{"{scratch}": result.Scratch, "{device}": string(result.Device)} {
			if bytes.Contains([]byte(pattern), []byte(marker)) {
				if value == "" {
					return streams{}, fmt.Errorf("missing mask value for %s", marker)
				}
				pattern = string(bytes.ReplaceAll([]byte(pattern), []byte(marker), []byte(regexp.QuoteMeta(value))))
			}
		}
		expression, err := regexp.Compile(pattern)
		if err != nil {
			return streams{}, err
		}
		if expression.MatchString("") {
			return streams{}, fmt.Errorf("mask %q matches empty text", pattern)
		}
		*stream = expression.ReplaceAllLiteral(*stream, []byte("<masked>"))
	}
	return output, nil
}

// Compare lists the observable fields that differ after applying the verb's masks.
func Compare(want, got *Result, masks []Mask) ([]string, error) {
	if want == nil || got == nil {
		return nil, fmt.Errorf("expected both baseline and replay results")
	}
	wantStreams, err := normalize(want, masks)
	if err != nil {
		return nil, err
	}
	gotStreams, err := normalize(got, masks)
	if err != nil {
		return nil, err
	}
	var diffs []string
	if !bytes.Equal(wantStreams.stdout, gotStreams.stdout) {
		diffs = append(diffs, "stdout")
	}
	if !bytes.Equal(wantStreams.stderr, gotStreams.stderr) {
		diffs = append(diffs, "stderr")
	}
	if want.Exit != got.Exit {
		diffs = append(diffs, fmt.Sprintf("exit: want %d, got %d", want.Exit, got.Exit))
	}
	if want.Receipts != nil && !reflect.DeepEqual(want.Receipts, got.Receipts) {
		diffs = append(diffs, "device receipts")
	}
	if !slices.Equal(want.Removed, got.Removed) {
		diffs = append(diffs, "removed files")
	}
	for _, group := range []struct {
		want, got map[string]Artifact
		name      string
	}{
		{want.Files, got.Files, "files"},
		{want.Records, got.Records, "records"},
	} {
		for name, entry := range group.want {
			if !reflect.DeepEqual(entry, group.got[name]) {
				diffs = append(diffs, group.name+"/"+name)
			}
		}
		for name := range group.got {
			if _, exists := group.want[name]; !exists {
				diffs = append(diffs, group.name+"/"+name)
			}
		}
	}
	slices.Sort(diffs)
	return diffs, nil
}

// Replay runs the shared comparison around one dispatch through a test's fake ports.
func Replay(c *Case, masks []Mask, dispatch func(*Case) (*Result, error)) ([]string, error) {
	if c == nil {
		return nil, fmt.Errorf("expected a corpus case")
	}
	input := *c
	input.Result = Result{}
	got, err := dispatch(&input)
	if err != nil {
		return nil, err
	}
	return Compare(&c.Result, got, masks)
}
