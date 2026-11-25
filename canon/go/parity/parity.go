// Package parity compares recorded and replayed CLI observations.
package parity

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"reflect"
	"regexp"
	"slices"
	"strings"

	"frostline/internal/strictjson"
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

// jsonStream is the mask stream that compares stdout as JSON: both sides are
// parsed and written back in one canonical form (sorted keys, no spacing, one
// number format), so key order and spacing, which a JSON reader cannot see, do
// not count as a difference. Text that is not JSON is compared as bytes.
const jsonStream = "json"

// canonicalJSON puts a JSON reply in one form: spacing and key order only. Numbers keep their written form, so 1 and 1.0
// stay different (an int and a float to a Python caller) and integers above 2^53 stay exact. A reply with a duplicate key,
// a key that differs only in case, invalid UTF-8 or trailing data is not canonicalised and is compared as bytes.
func canonicalJSON(raw []byte) ([]byte, bool) {
	if strictjson.Validate(raw) != nil {
		return nil, false
	}
	var value any
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	if err := decoder.Decode(&value); err != nil {
		return nil, false
	}
	if _, err := decoder.Token(); err == nil || !errors.Is(err, io.EOF) {
		return nil, false
	}
	canonical, err := json.Marshal(value)
	return canonical, err == nil
}

// jsonDropStream drops top-level fields of a JSON object reply before it is compared. The pattern names them,
// separated by commas. The reply is put in canonical form first, as the json stream does. Use it for fields that
// vary by run and mean nothing to a caller who compares behaviour: timings, process IDs, a run's own name and paths.
const jsonDropStream = "json-drop"

// fileNameStream rewrites every match in a produced file's name to <masked> on both sides before the files are
// compared, for names that carry a time or an ID.
const fileNameStream = "file-name"

// filePresenceStream names produced files (by regex on the masked file name) whose bytes are not compared, only
// their presence and name. Use it for a file whose content carries a value the caller does not control, such as the
// status-bar clock inside a saved tree.
const filePresenceStream = "file-presence"

func dropJSONFields(raw []byte, fields []string) []byte {
	var object map[string]json.RawMessage
	if json.Unmarshal(raw, &object) != nil {
		return raw
	}
	for _, field := range fields {
		delete(object, field)
	}
	out, err := json.Marshal(object)
	if err != nil {
		return raw
	}
	return out
}

func normalize(result *Result, masks []Mask) (streams, error) {
	output := streams{stdout: result.Stdout, stderr: result.Stderr}
	var drop []string
	for _, mask := range masks {
		if mask.Stream != jsonStream && mask.Stream != jsonDropStream {
			continue
		}
		if mask.Reason == "" {
			return streams{}, fmt.Errorf("mask requires a reason")
		}
		if mask.Stream == jsonDropStream {
			drop = append(drop, strings.Split(mask.Pattern, ",")...)
		}
		if canonical, ok := canonicalJSON(output.stdout); ok {
			output.stdout = canonical
		}
	}
	if len(drop) > 0 {
		output.stdout = dropJSONFields(output.stdout, drop)
	}
	for _, mask := range masks {
		if mask.Stream == jsonStream || mask.Stream == jsonDropStream {
			continue
		}
		if mask.Stream == fileNameStream || mask.Stream == filePresenceStream {
			if mask.Reason == "" || mask.Pattern == "" {
				return streams{}, fmt.Errorf("mask requires a pattern and reason")
			}
			continue
		}
		if mask.Reason == "" || mask.Pattern == "" {
			return streams{}, fmt.Errorf("mask requires a pattern and reason")
		}
		stream := &output.stdout
		switch mask.Stream {
		case "stdout":
		case "stderr":
			stream = &output.stderr
		case "png-file":
			continue
		case "png-json":
			normalized, err := normalizeInlinePNG(output.stdout, mask.Pattern)
			if err != nil {
				return streams{}, err
			}
			output.stdout = normalized
			continue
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
	fileRules, err := pngRules(masks)
	if err != nil {
		return nil, err
	}
	nameRules, err := fileNameRules(masks)
	if err != nil {
		return nil, err
	}
	presenceRules, err := compileRules(masks, filePresenceStream)
	if err != nil {
		return nil, err
	}
	for _, group := range []struct {
		want, got map[string]Artifact
		name      string
	}{
		{maskNames(want.Files, nameRules), maskNames(got.Files, nameRules), "files"},
		{want.Records, got.Records, "records"},
	} {
		for name, entry := range group.want {
			other, exists := group.got[name]
			if reflect.DeepEqual(entry, other) && exists {
				continue
			}
			if exists && group.name == "files" && slices.ContainsFunc(presenceRules, func(rule *regexp.Regexp) bool {
				return rule.MatchString(name)
			}) {
				continue
			}
			if exists && group.name == "files" && slices.ContainsFunc(fileRules, func(rule *regexp.Regexp) bool {
				return rule.MatchString(name)
			}) && equivalentPNG(&entry, &other) {
				continue
			}
			diffs = append(diffs, group.name+"/"+name)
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

func fileNameRules(masks []Mask) ([]*regexp.Regexp, error) {
	return compileRules(masks, fileNameStream)
}

// compileRules compiles the file-name patterns of one mask stream; a pattern that matches empty text is refused.
func compileRules(masks []Mask, stream string) ([]*regexp.Regexp, error) {
	var rules []*regexp.Regexp
	for _, mask := range masks {
		if mask.Stream != stream {
			continue
		}
		rule, err := regexp.Compile(mask.Pattern)
		if err != nil {
			return nil, fmt.Errorf("%s mask: %w", stream, err)
		}
		if rule.MatchString("") {
			return nil, fmt.Errorf("mask %q matches empty text", mask.Pattern)
		}
		rules = append(rules, rule)
	}
	return rules, nil
}

// maskNames returns the artifacts under their masked names. Two files whose names mask to the same text are kept
// apart (the later one gets a "#2", "#3" suffix in sorted order), so a mask can never hide a file; a side that
// produced a different number of such files shows as a difference.
func maskNames(files map[string]Artifact, rules []*regexp.Regexp) map[string]Artifact {
	if len(rules) == 0 {
		return files
	}
	names := make([]string, 0, len(files))
	for name := range files {
		names = append(names, name)
	}
	slices.Sort(names)
	out := make(map[string]Artifact, len(files))
	for _, name := range names {
		masked := name
		for _, rule := range rules {
			masked = rule.ReplaceAllLiteralString(masked, "<masked>")
		}
		unique := masked
		for n := 2; ; n++ {
			if _, taken := out[unique]; !taken {
				break
			}
			unique = fmt.Sprintf("%s#%d", masked, n)
		}
		out[unique] = files[name]
	}
	return out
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
