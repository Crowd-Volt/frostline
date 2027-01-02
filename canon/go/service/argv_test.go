package service

import (
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"frostline/cli/argparse"
	"frostline/schema"
)

func catalog(t *testing.T) *schema.Catalog {
	t.Helper()
	c, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	return &c
}

// roundTrip parses argv with the generated parser, writes the canonical argv, parses that, and requires the same verb and
// the same arguments.
func roundTrip(t *testing.T, cat *schema.Catalog, argv []string) bool {
	t.Helper()
	first, err := argparse.Parse(cat, argv, argparse.Options{Columns: 80})
	if err != nil || first.Help != "" {
		return false // a usage error or help: nothing to dispatch
	}
	verb := first.Verb
	top, _, _ := strings.Cut(verb, " ")
	canon, err := CanonicalArgv(cat, top, first.Args)
	if err != nil {
		t.Errorf("%q: %v", argv, err)
		return true
	}
	second, err := argparse.Parse(cat, append([]string{top}, canon...), argparse.Options{Columns: 80})
	if err != nil {
		t.Errorf("%q → %q: %v", argv, canon, err)
		return true
	}
	if second.Verb != verb || !sameArgs(first.Args, second.Args) {
		t.Errorf("%q → %q changed the arguments\n first %s\nsecond %s", argv, canon, show(first.Args), show(second.Args))
	}
	if _, err := schema.DecodeArgs(top, mustArgs(t, first.Args)); err != nil {
		t.Errorf("%q: generated decoder refused the parsed arguments: %v", argv, err)
	}
	return true
}

func mustArgs(t *testing.T, a schema.RawArgs) json.RawMessage {
	b, err := json.Marshal(a)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func sameArgs(a, b schema.RawArgs) bool {
	if len(a) != len(b) {
		return false
	}
	for k, v := range a {
		if !sameJSON(v, b[k]) {
			return false
		}
	}
	return true
}

func show(a schema.RawArgs) string {
	b, _ := json.Marshal(a) //nolint:errchkjson // test output
	return string(b)
}

// TestCanonicalArgvRoundTripsTheCorpus: every recorded corpus command line (W1-corpus) round-trips.
func TestCanonicalArgvRoundTripsTheCorpus(t *testing.T) {
	cat := catalog(t)
	paths, err := filepath.Glob(filepath.Join("..", "parity", "corpus", "*", "*", "case.json"))
	if err != nil || len(paths) < 20 {
		t.Fatalf("corpus: %d cases %v", len(paths), err)
	}
	n := 0
	for _, p := range paths {
		b, err := os.ReadFile(p) //nolint:gosec // repository fixtures
		if err != nil {
			t.Fatal(err)
		}
		var c struct {
			Argv []string `json:"argv"`
		}
		if err := json.Unmarshal(b, &c); err != nil {
			t.Fatal(err)
		}
		argv := c.Argv
		if len(argv) >= 2 && argv[0] == "--device" {
			argv = argv[2:] // the device travels as the call's device member
		}
		if roundTrip(t, cat, argv) {
			n++
		}
	}
	t.Logf("%d corpus command lines round-tripped", n)
}

// TestCanonicalArgvRoundTripsEveryArgument builds, for every verb, one command line per argument (each option with a
// sample value, each positional) and requires the round trip.
func TestCanonicalArgvRoundTripsEveryArgument(t *testing.T) {
	cat := catalog(t)
	n := 0
	for name, v := range cat.Verbs {
		if v.Grammar() == nil || strings.Contains(name, " ") {
			continue
		}
		for _, a := range v.Grammar().Arguments {
			if a.Action == "help" || a.Action == "subparsers" || len(a.Flags) == 0 {
				continue
			}
			for _, sample := range samples(a) {
				if roundTrip(t, cat, append(append([]string{name}, a.Flags[len(a.Flags)-1]), sample...)) {
					n++
				}
			}
		}
	}
	t.Logf("%d single-option command lines round-tripped", n)
	if n < 280 { // 297 after the SURFACE-V2 flag deletions (was 300+ with the 43 --timeout aliases)
		t.Fatalf("only %d", n)
	}
}

func samples(a *schema.Argument) [][]string {
	value := "x"
	switch a.Type {
	case "int":
		value = "3"
	case "float", "duration", "tap_target":
		value = "2.5"
	}
	if len(a.Choices) > 0 {
		var c any
		if json.Unmarshal(a.Choices[0], &c) == nil {
			if s, ok := c.(string); ok {
				value = s
			} else {
				value = strings.TrimSpace(string(a.Choices[0]))
			}
		}
	}
	switch {
	case a.Action == "storetrue" || a.Action == "storefalse" || (a.Nargs.Pattern == "fixed" && a.Nargs.Count == 0):
		return [][]string{nil}
	case a.Nargs.Pattern == "fixed" && a.Nargs.Count > 1:
		out := make([]string, a.Nargs.Count)
		for i := range out {
			out[i] = value
		}
		return [][]string{out}
	case a.Nargs.Pattern == "+" || a.Nargs.Pattern == "*":
		return [][]string{{value, value}}
	}
	return [][]string{{value}, {"-" + value}}
}

func TestCanonicalArgvShapes(t *testing.T) {
	cat := catalog(t)
	first, err := argparse.Parse(cat, []string{"tap", "200", "400", "--hold-ms", "600", "--text=-x"}, argparse.Options{})
	if err != nil {
		t.Fatal(err)
	}
	got, err := CanonicalArgv(cat, "tap", first.Args)
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(got, []string{"--hold-ms=600", "--text=-x", "200", "400"}) {
		t.Fatalf("%q", got)
	}
}

// Option-shaped values that would stand alone on the command line are refused before anything runs; bound single
// values are not (they ride with their option). The typed call can carry any string the generated parser would never
// produce, so the encoder is tested on the typed arguments themselves.
func TestOptionShapedMultiValuesAreRefused(t *testing.T) {
	cat := catalog(t)
	raw := func(verb, args string) (schema.RawArgs, error) {
		if _, err := schema.DecodeArgs(verb, json.RawMessage(args)); err != nil {
			return nil, err
		}
		var r schema.RawArgs
		err := json.Unmarshal([]byte(args), &r)
		return r, err
	}
	refused := []struct{ verb, args string }{
		{"gesture", `{"kind":"pinch","values":["--device=evil","x"]}`},
		{"gesture", `{"kind":"drag","values":["a","--"]}`},
		{"wait", `{"cond":["file","--run-owner-only"]}`},
		{"wait", `{"cond":["-x","y"]}`},
	}
	for _, c := range refused {
		args, err := raw(c.verb, c.args)
		if err != nil {
			t.Fatalf("%s %s: %v", c.verb, c.args, err)
		}
		if canon, err := CanonicalArgv(cat, c.verb, args); !errors.Is(err, ErrUnencodable) {
			t.Errorf("%s %s encoded as %q", c.verb, c.args, canon)
		}
	}
	for _, c := range []struct{ verb, args string }{{"gesture", `{"kind":"multitouch","values":["paths.json"]}`}, {"wait", `{"cond":["file","-5"]}`},
		{"tap", `{"text":"--device=evil"}`}} {
		args, err := raw(c.verb, c.args)
		if err != nil {
			t.Fatalf("%s %s: %v", c.verb, c.args, err)
		}
		if _, err := CanonicalArgv(cat, c.verb, args); err != nil {
			t.Errorf("%s %s: %v", c.verb, c.args, err)
		}
	}
}

// Every example of the help is a command line that the core takes: `device location set -- -33.8688,151.2093` was refused.
func TestEveryExampleOfTheHelpReachesTheCore(t *testing.T) {
	cat, tried := catalog(t), 0
	for verb := range cat.Verbs {
		g := cat.Parser(verb)
		if g == nil {
			continue
		}
		for line := range strings.Lines(g.Epilog) {
			words, found := strings.CutPrefix(strings.TrimSpace(line), "frostline ")
			if words, _, _ = strings.Cut(words, "  "); !found || strings.ContainsAny(words, "'\"|<>$&;#") || strings.Contains(words, "...") || words == "help --all" || !strings.HasPrefix(words+" ", verb+" ") {
				continue // a line for a shell, a walk through several commands, or what the front answers itself
			}
			tried++
			first, err := argparse.Parse(cat, strings.Fields(words), argparse.Options{Columns: 80})
			if err != nil {
				t.Errorf("%s: its help shows %q: %v", verb, words, err)
				continue
			}
			argv, err := CanonicalArgv(cat, first.Verb, first.Args)
			if err != nil {
				t.Errorf("%s: its help shows %q: %v", verb, words, err)
				continue
			}
			second, err := argparse.Parse(cat, append(strings.Fields(first.Verb), argv...), argparse.Options{Columns: 80})
			if err != nil || !sameArgs(first.Args, second.Args) {
				t.Errorf("%s: %q became %q: %v", verb, words, argv, err)
			}
		}
	}
	if tried < 50 {
		t.Errorf("only %d examples were tried", tried)
	}
}

// A label that starts with "-" is refused where it stands alone, and the refusal names a call that finds it: one that the encoder takes.
func TestARefusedLabelNamesTheCallThatFindsIt(t *testing.T) {
	cat := catalog(t)
	for _, c := range []struct{ verb, args, says, instead, argv string }{
		{"tap", `{"x":"-Loading"}`, `; give it as text: --text=-Loading`, `{"text":"-Loading"}`, "--text=-Loading"},
		{"wait", `{"label":"-- Loading","gone":true}`, `; leave the dash out and let it be part of a longer label: Loading --contains`,
			`{"label":"Loading","gone":true,"contains":true}`, "--gone --contains Loading"},
		{"wait", `{"label":"--","gone":true}`, `could be read as an option`, "", ""},
		{"gesture", `{"kind":"drag","values":["-a","1"]}`, `could be read as an option`, "", ""},
	} {
		var args, instead schema.RawArgs
		if err := json.Unmarshal([]byte(c.args), &args); err != nil {
			t.Fatal(err)
		}
		if _, err := CanonicalArgv(cat, c.verb, args); !errors.Is(err, ErrUnencodable) || !strings.HasSuffix(err.Error(), c.says) {
			t.Errorf("%s %s: %v", c.verb, c.args, err)
		}
		if c.instead == "" {
			continue
		}
		if err := json.Unmarshal([]byte(c.instead), &instead); err != nil {
			t.Fatal(err)
		}
		if argv, err := CanonicalArgv(cat, c.verb, instead); err != nil || strings.Join(argv, " ") != c.argv {
			t.Errorf("%s %s: %q %v", c.verb, c.instead, argv, err)
		}
	}
}

// The named call is meant to be pasted: a shell hands on exactly the label that was refused.
func TestTheCallThatARefusalNamesIsOneWordInAShell(t *testing.T) {
	cat := catalog(t)
	ran := filepath.Join(t.TempDir(), "ran")
	for _, label := range []string{"-Loading", "-5 °C", "- 5", "-$5 off", "-$HOME", "-`touch " + ran + "`", "-$(touch " + ran + ")", `-a\b`, `-say "hi"`, "-it's", "-50% !",
		"-日本", "-\u00a0x", "-👍🏽 ok", "- - a", "-@e2", "-x; touch " + ran, "-line\nbreak", "-\x1b[2Jx"} {
		for verb, key := range map[string]string{"tap": "x", "wait": "label"} {
			_, err := CanonicalArgv(cat, verb, schema.RawArgs{key: mustQuote(label)})
			if !errors.Is(err, ErrUnencodable) {
				t.Fatalf("%s %q: %v", verb, label, err)
			}
			_, says, named := strings.Cut(err.Error(), map[string]string{"tap": "; give it as text: ", "wait": "part of a longer label: "}[verb])
			if control := strings.ContainsAny(label, "\n\x1b"); control == named {
				t.Errorf("%s %q: %v", verb, label, err)
				continue
			} else if control {
				continue
			}
			want := map[string]string{"tap": "--text=" + label, "wait": strings.TrimLeft(label, "- ") + "\x00--contains"}[verb] + "\x00"
			got, err := exec.CommandContext(t.Context(), "bash", "-c", `printf '%s\0' `+says).Output() //nolint:gosec // the sentence under test
			if err != nil || string(got) != want {
				t.Errorf("%s %q: %s gives the shell %q (%v)", verb, label, says, got, err)
			}
		}
	}
	if _, err := os.Stat(ran); err == nil {
		t.Error("a label was run as a command")
	}
}

func TestNewLegacyVerbsEncodeThroughTheirSchema(t *testing.T) {
	decoders := SchemaDecoders(catalog(t))
	for _, tc := range []struct {
		verb string
		args json.RawMessage
		want []string
	}{} {
		decoder := decoders[tc.verb]
		if decoder == nil {
			t.Fatalf("no decoder for %s", tc.verb)
		}
		args, err := decoder(tc.args)
		if err != nil {
			t.Fatal(err)
		}
		if !reflect.DeepEqual(args.Argv(), tc.want) {
			t.Errorf("%s argv %q, want %q", tc.verb, args.Argv(), tc.want)
		}
		field := "path"
		for _, value := range []string{"--device=foreign", "--"} {
			if _, err := decoder(mustArgs(t, schema.RawArgs{field: mustQuote(value)})); err == nil {
				t.Errorf("%s accepted standalone value %q", tc.verb, value)
			}
		}
	}
}

// An invite code may start with "-": _enroll's positionals are written after "--" (and only then), and every other verb
// still refuses a dash-led positional.
func TestEnrollPositionalsFollowTheEndOfOptions(t *testing.T) {
	cat := catalog(t)
	for _, c := range []struct {
		args string
		want []string
	}{
		{`{"action":"redeem","value":"-abcDEF"}`, []string{"--", "redeem", "-abcDEF"}},
		{`{"action":"redeem","value":"abcDEF"}`, []string{"redeem", "abcDEF"}},
	} {
		var raw schema.RawArgs
		if err := json.Unmarshal([]byte(c.args), &raw); err != nil {
			t.Fatal(err)
		}
		got, err := CanonicalArgv(cat, "_enroll", raw)
		if err != nil || !reflect.DeepEqual(got, c.want) {
			t.Errorf("%s: %q, %v; want %q", c.args, got, err, c.want)
		}
	}
}
