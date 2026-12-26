package argparse

import (
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"frostline/schema"
)

func TestParsedArgumentsUseGeneratedTypes(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	cases := []struct {
		verb  string
		key   string
		value string
		argv  []string
	}{
		{"look", "scale", `"native"`, []string{"look", "--scale", "native"}},
		{"look", "out", `"x.png"`, []string{"look", "--out", "x.png"}},
		{"app list", "json", "", []string{"app", "list", "--json"}},
		{"state clear", "keep_keychain", "true", []string{"state", "clear", "Demo", "--keep-keychain"}},
		{"device list", "all", "true", []string{"device", "list", "--all"}},
		{"net probe", "method", `"HEAD"`, []string{"net", "probe", "https://example.invalid", "--method", "HEAD"}},
		{"tap", "x", `"@e4~s12"`, []string{"tap", "e4~g12"}},
		{"up", "minutes", "20", []string{"up", "--minutes=20"}},
		{"test flow", "env_file", `["one.env","two.env"]`, []string{"test", "flow", "run.yaml", "--env-file", "one.env", "--env-file=two.env"}},
	}
	for _, test := range cases {
		t.Run(test.verb+" "+test.key, func(t *testing.T) {
			result, err := Parse(&catalog, test.argv, Options{})
			if err != nil {
				t.Fatal(err)
			}
			if result.Verb != test.verb || result.Help != "" || string(result.Args[test.key]) != test.value {
				t.Fatalf("unexpected parse: %+v", result)
			}
			wire, err := schema.EncodeArgs(result.Verb, result.Args)
			if err != nil {
				t.Fatal(err)
			}
			if !json.Valid(wire) {
				t.Fatalf("invalid argument object %q", wire)
			}
		})
	}
}

// A path after look is a file the verb used to write: the answer says where that went, and a flag typo keeps its own hint.
func TestLookWithAPathPointsToScreenshot(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for _, argv := range [][]string{{"look", "out.png"}, {"look", "--labels", "5", "out.png"}} {
		_, perr := Parse(&catalog, argv, Options{Device: "d1"})
		var usage *UsageError
		if !errors.As(perr, &usage) || usage.Verb != "look" || usage.Said().Next != "frostline --device d1 look --out out.png" || !strings.Contains(usage.Message, "look no longer saves a file") {
			t.Fatalf("%q: %+v (%v)", argv, usage, perr)
		}
	}
	_, err = Parse(&catalog, []string{"look", "--imagee"}, Options{})
	var usage *UsageError
	if !errors.As(err, &usage) || strings.Contains(usage.Message, "no longer saves") {
		t.Fatalf("a flag typo took the file hint: %+v", usage)
	}
}

// `frostline down phone1` said "unrecognized arguments: phone1" and named no command that ends that phone.
func TestAWordThatNamesADeviceIsAnsweredWithTheCommandForIt(t *testing.T) {
	t.Parallel()
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		next string
		argv []string
	}{
		{"frostline --device phone1 down", []string{"down", "phone1"}},
		{"frostline --device phone1 down", []string{"down", "--wait", "phone1"}},
		{"frostline --device My-2 status", []string{"status", "My-2"}},
		{"frostline down --help", []string{"down", "all"}}, // its own option, never a device called all; the answer does not say `down --all`: it ends the devices of others too
		{"frostline logs --native", []string{"logs", "native"}},
		{"frostline report --help", []string{"report", "out"}}, // its option wants a value
		{"frostline device --help", []string{"device", "list", "mine"}},
		{"frostline down --help", []string{"down", "phone1", "phone2"}},  // two names: no one command does it
		{"frostline down --help", []string{"down", "./My.app"}},          // no device is called that
		{"frostline down --help", []string{"down", "a-name-of-17-char"}}, // nor that: too long
		{"frostline gc --help", []string{"gc", "all"}},                   // gc works on no device
		{"frostline look --out phone1", []string{"look", "phone1"}},      // look has its own answer
	} {
		_, perr := Parse(&catalog, c.argv, Options{})
		var usage *UsageError
		if !errors.As(perr, &usage) {
			t.Fatalf("%q was taken: %v", c.argv, perr)
		}
		if next := usage.Said().Next; next != c.next {
			t.Errorf("%q: next is %q, want %q (%s)", c.argv, next, c.next, usage.Message)
		}
		if strings.Contains(c.next, "--device") != strings.Contains(usage.Message, "a device is named before the verb") {
			t.Errorf("%q: the message does not go with it: %s", c.argv, usage.Message)
		}
	}
}

// A line that is no call is told one command that runs: the options of the verb that was meant, or of every verb.
func TestAUsageErrorsNextStepRuns(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	const whole = "every verb; with --json for agents"
	for word := range catalog.Root.VerbHints {
		t.Run(word, func(t *testing.T) { step(t, &catalog, []string{word}, "", "") })
	}
	step(t, &catalog, []string{"click"}, "frostline tap --help", "tap LABEL   (or: tap X Y)")
	step(t, &catalog, []string{"photos"}, "frostline device --help", "device media add FILE...   (help media)")
	step(t, &catalog, []string{"location"}, "frostline help", "")
	step(t, &catalog, []string{"info"}, "frostline --device d1 status", "")
	for _, word := range []string{"expo", "metro", "react-native", "reactnative"} { // two of fifty fresh agents asked for `help expo` and were sent to report
		step(t, &catalog, []string{word}, "frostline rn --help", "React Native and Expo: rn up opens the project of this folder, rn reload shows an edit")
	}
	step(t, &catalog, []string{"kill"}, "frostline down --help", "down")
	step(t, &catalog, []string{"lokk"}, "frostline look --help", "")
	step(t, &catalog, []string{"qqqqqqqq"}, "frostline help", whole)
	step(t, &catalog, nil, "frostline help", whole)
	step(t, &catalog, []string{"look", "--imagee"}, "frostline look --help", "did you mean --image?")
	step(t, &catalog, []string{"look", "--zzzzzzzz"}, "frostline look --help", "")
	for _, side := range []string{"up", "down", "left", "right"} { // d.swipe("up") is the same in a script
		step(t, &catalog, []string{"swipe", side}, "frostline --device d1 swipe --toward "+side, wayOfTheFinger)
	}
	step(t, &catalog, []string{"swipe", "--settle", "up", "300"}, "frostline --device d1 swipe --toward up", wayOfTheFinger)
	for _, argv := range [][]string{{"swipe", "upwards"}, {"swipe", "200", "up"}, {"swipe", "--", "-5x"}} {
		if _, err := Parse(&catalog, argv, Options{}); err == nil || strings.Contains(err.Error(), "--toward") {
			t.Errorf("%q: %v", argv, err)
		}
	}
}

// step is what the refusal of argv says to do: command and hint, "" for any. The command is one that the parser takes, or help.
func step(t *testing.T, catalog *schema.Catalog, argv []string, command, hint string) {
	t.Helper()
	_, err := Parse(catalog, argv, Options{Device: "d1"})
	var usage *UsageError
	if !errors.As(err, &usage) {
		t.Fatalf("%q: %v", argv, err)
	}
	said := usage.Said()
	if command != "" && said.Next != command || hint != "" && said.Hint != hint {
		t.Errorf("%q: %+v", argv, said)
	}
	words := strings.Fields(said.Next)
	if len(words) < 2 || words[0] != "frostline" {
		t.Fatalf("%q: %+v", argv, said)
	}
	if words[1] == "--device" {
		words = words[2:]
	}
	if _, err := Parse(catalog, words[1:], Options{}); err != nil && words[1] != "rn" { // rn is a program of its own, with a parser of its own
		t.Errorf("%q: %s does not run: %v", argv, said.Next, err)
	}
	if human := usage.Human(false, false); !strings.Contains(human, "\n  Next:  "+said.Next+"\n") {
		t.Errorf("%q: %s", argv, human)
	}
}

// A PIN pad's keys are labels that read as numbers (`tap-label 1` was how they were tapped): a number alone is the label,
// as typed; two numbers are a point.
func TestALoneNumberIsTapsLabelAndTwoAreAPoint(t *testing.T) {
	t.Parallel()
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		x, y string
		line []string
	}{
		{`"1"`, "null", []string{"tap", "1"}},
		{`"007"`, "null", []string{"tap", "007", "--wait", "5"}},
		{"1", "2", []string{"tap", "1", "2"}},
		{`"Sign in"`, "null", []string{"tap", "Sign in"}},
	} {
		parsed, err := Parse(&catalog, c.line, Options{})
		if err != nil {
			t.Fatalf("%q: %v", c.line, err)
		}
		if x, y := string(parsed.Args["x"]), string(parsed.Args["y"]); x != c.x || y != c.y {
			t.Errorf("%q: x %s y %s, want x %s y %s", c.line, x, y, c.x, c.y)
		}
	}
}

// 12-16 onboarding agents: `frostline --version` off a terminal printed the whole JSON source offer. JSON is asked for by
// name (--json before any --, or FROSTLINE_OUTPUT=json); stdout being no terminal does not ask for it.
func TestAskedVerbose(t *testing.T) {
	for line, want := range map[string]bool{"up X": false, "up X --verbose": true, "-v up X": true, "up X -- --verbose": false, "up -- -v": false} {
		if got := AskedVerbose(strings.Fields(line)); got != want {
			t.Errorf("%s: %v", line, got)
		}
	}
}

func TestAskedJSONIsNamedNotImplied(t *testing.T) {
	env := func(mode string) func(string) string {
		return func(key string) string {
			if key == "FROSTLINE_OUTPUT" {
				return mode
			}
			return ""
		}
	}
	cases := []struct {
		mode string
		argv []string
		want bool
	}{
		{"", []string{"version"}, false},
		{"", []string{"--version"}, false},
		{"", []string{"version", "--json"}, true},
		{"", []string{"--json", "version"}, true},
		{"", []string{"version", "--", "--json"}, false},
		{"json", []string{"version"}, true},
		{"JSON", []string{"version"}, true},
		{"human", []string{"version"}, false},
		{"human", []string{"version", "--json"}, true},
	}
	for _, tc := range cases {
		opts := Terminal(80, false, env(tc.mode))
		if got := opts.AskedJSON(tc.argv); got != tc.want {
			t.Errorf("FROSTLINE_OUTPUT=%q %v: asked %v, want %v", tc.mode, tc.argv, got, tc.want)
		}
		if tc.mode == "" && !opts.JSON {
			t.Errorf("off a terminal the other answers stay JSON by default")
		}
	}
}
