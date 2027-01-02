package suite

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"frostline/domain/nextstep"
	"frostline/schema"
)

// MaxShards is the most jobs of a CI matrix one suite is split over (GitHub's own limit of a matrix).
const MaxShards = 256

var shardWord = regexp.MustCompile(`^([1-9][0-9]{0,2})/([1-9][0-9]{0,2})$`)

// TestHandles lists the arguments of `test xctest` that this package acts on.
func TestHandles() []string {
	return []string{"devices", "enable_code_coverage", "output", "shard", "timings"}
}

// testArgs are the arguments of the call that the split reads itself.
type testArgs struct {
	Devices     *int     `json:"devices"`
	Shard       *string  `json:"shard"`
	Timings     *string  `json:"timings"`
	Output      *string  `json:"output"`
	Junit       *string  `json:"junit"`
	Name        *string  `json:"name"`
	EvidenceDir *string  `json:"evidence_dir"`
	Part        *string  `json:"part"`
	Target      *string  `json:"target"`
	Xctestrun   *string  `json:"xctestrun"`
	TargetName  *string  `json:"target_name"`
	Only        []string `json:"only"`
	List        bool     `json:"list"`
	Coverage    bool     `json:"enable_code_coverage"`
}

// ParseTests reads a parsed call; g is the grammar it was parsed with.
func ParseTests(g *schema.Grammar, args schema.RawArgs, cwd string, now time.Time) (*TestOptions, *testArgs, *Error) {
	bad := func(format string, a ...any) (*TestOptions, *testArgs, *Error) {
		return nil, nil, &Error{Kind: "usage", Message: fmt.Sprintf(format, a...), Next: nextstep.Help("test xctest"), Code: 2}
	}
	raw, err := json.Marshal(args)
	if err != nil {
		return bad("%v", err)
	}
	var a testArgs
	if err = json.Unmarshal(raw, &a); err != nil {
		return bad("%v", err)
	}
	o := &TestOptions{Shards: 1, Devices: 1, Coverage: a.Coverage}
	if a.Devices != nil {
		if o.Devices = *a.Devices; o.Devices < 1 || o.Devices > MaxDevices {
			return bad("--devices takes 1 to %d (devices of one suite; the box admits fewer when it is short of CPUs or memory)", MaxDevices)
		}
	}
	if a.Shard != nil {
		m := shardWord.FindStringSubmatch(*a.Shard)
		if m == nil {
			return bad("--shard takes I/N, for example 1/3 for the first of three")
		}
		i, _ := strconv.Atoi(m[1])
		if o.Shards, _ = strconv.Atoi(m[2]); i > o.Shards || o.Shards > MaxShards {
			return bad("--shard %s: I is 1 to N, and N at most %d", *a.Shard, MaxShards)
		}
		o.Shard = i - 1
	}
	if a.Devices == nil && a.Shard == nil && !a.Coverage {
		return bad("--timings and --output go with --devices, --shard or --enable-code-coverage")
	}
	if a.EvidenceDir != nil || a.Part != nil {
		return bad("a suite on several devices has its results in --output")
	}
	own := "-" + strings.ToLower(rand.Text()[:6]) // two suites may begin in the same second, in the same folder
	if o.Name = "test-" + now.UTC().Format("20060102T150405") + own; a.Name != nil && *a.Name != "" {
		o.Name = *a.Name
	}
	if o.Output = filepath.Join(cwd, "frostline-test-"+now.UTC().Format("20060102-150405")+own); a.Output != nil && *a.Output != "" {
		o.Output = absolute(*a.Output, cwd)
	}
	if a.Junit != nil && *a.Junit != "" {
		o.JUnit = absolute(*a.Junit, cwd)
	}
	if a.Timings != nil && *a.Timings != "" {
		*a.Timings = absolute(*a.Timings, cwd)
	}
	rest := schema.RawArgs{}
	for name, value := range args {
		switch name {
		case "devices", "shard", "timings", "output", "junit", "name", "evidence_dir", "part", "list", "enable_code_coverage":
		default:
			rest[name] = value
		}
	}
	words, err := commandWords(g, rest)
	if err != nil {
		return bad("%v", err)
	}
	o.Command = []string{"test", "xctest"}
	if o.Coverage {
		o.Command = append(o.Command, "--profiles")
	}
	o.Command = append(o.Command, words...)
	return o, &a, nil
}

// commandWords writes parsed arguments as the words of a command again. An argument at its default is left out.
func commandWords(g *schema.Grammar, args schema.RawArgs) ([]string, error) {
	if g == nil {
		return nil, errors.New("this command is not in the catalog")
	}
	var options, positionals []string
	for _, a := range g.Arguments {
		raw := bytes.TrimSpace(args[a.Name])
		if len(raw) == 0 || bytes.Equal(raw, []byte("null")) || bytes.Equal(raw, bytes.TrimSpace(a.Default)) || a.Action == "help" {
			continue
		}
		var values []any
		if a.Action == "append" {
			if err := json.Unmarshal(raw, &values); err != nil {
				return nil, fmt.Errorf("%s: %w", a.Name, err)
			}
		} else {
			var one any
			if err := json.Unmarshal(raw, &one); err != nil {
				return nil, fmt.Errorf("%s: %w", a.Name, err)
			}
			values = []any{one}
		}
		for _, v := range values {
			text := ""
			switch v := v.(type) {
			case bool:
				if v {
					options = append(options, a.Flags[len(a.Flags)-1])
				}
				continue
			case string:
				text = v
			case float64:
				text = strconv.FormatFloat(v, 'f', -1, 64)
			default:
				return nil, fmt.Errorf("%s has a value that no word can carry", a.Name)
			}
			if len(a.Flags) == 0 {
				positionals = append(positionals, text)
			} else {
				options = append(options, a.Flags[len(a.Flags)-1]+"="+text)
			}
		}
	}
	return append(options, positionals...), nil
}

// RouteTests runs `test xctest PRODUCTS` with --devices, --shard or --enable-code-coverage.
func RouteTests(ctx context.Context, args schema.RawArgs, f Front) int {
	catalog, err := schema.Commands()
	if err != nil {
		return f.Failure(err)
	}
	cwd, err := os.Getwd()
	if err != nil {
		return f.Failure(err)
	}
	o, a, problem := ParseTests(catalog.Parser("test xctest"), args, cwd, time.Now())
	if problem != nil {
		return f.Refuse(problem.Kind, problem.Message, problem.Next, problem.Code)
	}
	if f.Root {
		return f.Refuse("usage", "run the suite as your own account without sudo", nextstep.Step{}, 2)
	}
	timings := ""
	if a.Timings != nil {
		timings = *a.Timings
	}
	times, err := testTimes(timings)
	if err != nil {
		return f.Refuse("usage", err.Error(), nextstep.Help("test xctest"), 2)
	}
	stopOn := []os.Signal{os.Interrupt, syscall.SIGTERM} // as a suite of flows (Route)
	if !signal.Ignored(syscall.SIGHUP) {
		stopOn = append(stopOn, syscall.SIGHUP)
	}
	ctx, stop := signal.NotifyContext(ctx, stopOn...)
	defer stop()
	listed, code, said := list(ctx, f.Call, a)
	if listed == nil {
		_, _ = f.Stdout.Write(said) // the box's own answer: the products cannot be read, or the box cannot be reached
		return code
	}
	plan := newTestPlan(listed, o.Shards, times)
	if a.List {
		return writeList(f, listed, plan, o)
	}
	var sayMu sync.Mutex
	say := func(text string) { sayMu.Lock(); defer sayMu.Unlock(); _, _ = fmt.Fprintln(f.Stderr, text) }
	if err := freshOutput(o.Output); err != nil {
		return f.Refuse("usage", err.Error(), nextstep.Help("test xctest"), 2)
	}
	r := runParts(ctx, o, plan, Env{Call: f.Call, Say: say, Now: time.Now})
	s := r.report(listed, ctx.Err() != nil)
	if o.Coverage {
		tools, have := findLLVM(os.Getenv("PATH"), os.Getenv("BKIT_PREFIX"))
		note := ""
		if s.Coverage, note = r.coverage(ctx, s, productsFolder(a, cwd), tools, have); note != "" && !slices.Contains(s.Notes, note) {
			s.Notes = append(s.Notes, note)
		}
	}
	if err := s.write(); err != nil {
		return f.Failure(err)
	}
	if !f.JSON {
		_, _ = io.WriteString(f.Stdout, strings.Join(TestLines(s), "\n")+"\n")
		return s.Exit
	}
	short := *s // the answer has the counts and what is wrong; each test is in summary.json
	short.Tests = nil
	var buf bytes.Buffer
	encoder := json.NewEncoder(&buf)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(&short); err != nil {
		return f.Failure(err)
	}
	_, _ = f.Stdout.Write(buf.Bytes())
	return s.Exit
}

// freshOutput makes the results folder. One that holds the parts of an earlier run is refused: their files would be taken for this run's.
func freshOutput(dir string) error {
	if _, err := os.Lstat(filepath.Join(dir, "parts")); err == nil {
		return fmt.Errorf("--output %s holds the results of an earlier run: name another folder, or remove it", dir)
	}
	if err := os.MkdirAll(filepath.Join(dir, "parts"), 0o755); err != nil { //nolint:gosec // the caller's own results folder
		return fmt.Errorf("--output: %w", err)
	}
	return nil
}

// list reads the bundle's tests on the box, without a device; nil, with the box's exit code and answer, when it cannot.
func list(ctx context.Context, call Caller, a *testArgs) (*Listing, int, []byte) {
	words := []string{"test", "xctest"}
	if a.Xctestrun != nil {
		words = append(words, "--xctestrun", *a.Xctestrun)
	}
	if a.TargetName != nil {
		words = append(words, "--target", *a.TargetName)
	}
	for _, name := range a.Only {
		words = append(words, "--only="+name)
	}
	if a.Target != nil {
		words = append(words, *a.Target)
	}
	code, last := call(ctx, "", append(words, "--list"), nil)
	var l struct {
		Listing
		OK bool `json:"ok"`
	}
	if code != 0 || json.Unmarshal(last, &l) != nil || !l.OK {
		return nil, max(code, 1), append(last, '\n')
	}
	return &l.Listing, 0, nil
}

// writeList is --list with --shard: the tests of that shard, without running anything.
func writeList(f Front, l *Listing, p *testPlan, o *TestOptions) int {
	all := part{classes: p.shards[o.Shard], loose: p.loose && o.Shard == 0}
	names := []string{}
	for _, i := range all.classes {
		names = append(names, p.all[i].name)
	}
	tests := p.tests(&all)
	if tests == nil {
		tests = []string{}
	}
	answer := map[string]any{"ok": true, "cmd": "test xctest", "target": l.Target, "suite": p.digest, "classes": names, "selected": tests, "selected_count": len(tests),
		"rest": all.loose, "shard": ShardOf{Plan: p.id, Index: o.Shard + 1, Count: o.Shards}}
	if f.JSON {
		data, err := json.Marshal(answer)
		if err != nil {
			return f.Failure(err)
		}
		_, _ = f.Stdout.Write(append(data, '\n'))
		return 0
	}
	_, _ = fmt.Fprintf(f.Stdout, "%s, shard %d of %d: %d tests of %d classes\n%s\n", l.Target, o.Shard+1, o.Shards, len(tests), len(names), strings.Join(tests, "\n"))
	return 0
}
