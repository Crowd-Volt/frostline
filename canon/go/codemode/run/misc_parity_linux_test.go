//go:build linux

package run

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"

	"frostline/codemode/runjson"
	"frostline/schema"
)

// test_code_mode_parity.py's broker checks, against the Go broker: each option of a method that calls the CLI puts its flag on
// the command line (FlagsReachTheCli), and a CLI-only flag reaches no command line through any door
// (CliOnlyFlagsNeverReachTheCli). The catalog-only checks stay in the Python file.

type parityAgent struct {
	Options      map[string]any    `json:"options"`
	CliOnlyFlags map[string]string `json:"cli_only_flags"`
	Args         any               `json:"args"`
	Path         string            `json:"path"`
	Custom       string            `json:"custom"`
	Direct       string            `json:"direct"`
	Route        string            `json:"route"`
	Fanout       bool              `json:"fanout"`
}

type parityRoute struct {
	Flags map[string]string `json:"flags"`
}

type parityOperation struct {
	Agent  *parityAgent           `json:"agent"`
	Routes map[string]parityRoute `json:"routes"`
}

// parityCatalog is stack/tools/verbs.json's operations, in path order, and its routes by name.
func parityCatalog(t *testing.T) (paths []string, operations map[string]parityOperation, routes map[string]parityRoute) {
	t.Helper()
	text, err := os.ReadFile("../../../stack/tools/verbs.json")
	if err != nil {
		t.Fatal(err)
	}
	var catalog struct {
		Operations map[string]parityOperation `json:"operations"`
	}
	if err = json.Unmarshal(text, &catalog); err != nil {
		t.Fatal(err)
	}
	routes = map[string]parityRoute{}
	for path, operation := range catalog.Operations {
		paths = append(paths, path)
		for name, route := range operation.Routes {
			routes[name] = route
		}
	}
	slices.Sort(paths)
	return paths, catalog.Operations, routes
}

// parityPending is the operations whose flags another change decides: name the change.
var parityPending = map[string]string{
	"look": "the Code Mode d.look scale:native lane owns look's options",
}

// parityNotACLICall is the methods whose options no one CLI call carries as written: the broker's store, the agent's machine, a
// gesture's route per kind, a take the prelude starts and stops.
var parityNotACLICall = map[string]bool{"artifacts": true, "machine": true, "gesture": true, "record": true}

// parityNeeds is the arguments a method needs before an option can be shown, beyond its required ones (nil drops one).
var parityNeeds = map[string]map[string]any{
	"up":              {"app": "demo"},
	"tap":             {"target": "OK"},
	"type":            {"text": "hi", "into": "Name"},
	"key":             {"name": "home"},
	"swipe":           {"x1": 10, "y1": 20, "x2": 30, "y2": 40, "holdMs": 100},
	"wait":            {"label": "OK"},
	"net probe":       {"url": "https://example.test"},
	"device open-url": {"url": "https://example.test"},
	"test flow":       {"file": "flow.yaml"},
	"fork":            {"url": "https://example.test"},
	"device location": {"change": "route", "points": "27.7,85.3 27.8,85.4"},
}

// parityOptionNeeds is parityNeeds per (path, option).
var parityOptionNeeds = func() map[[2]string]map[string]any {
	needs := map[[2]string]map[string]any{
		{"tap", "count"}:     {"target": map[string]any{"x": 5, "y": 5}}, // a double tap at a point; a label's taps are calls of their own
		{"swipe", "curve"}:   {"holdMs": nil},
		{"swipe", "fingers"}: {"holdMs": nil},
	}
	for _, key := range []string{"still", "ms", "orAfter", "whole", "region", "ignore"} {
		needs[[2]string{"wait", key}] = map[string]any{"label": nil, "still": true}
	}
	for _, key := range []string{"for", "hold"} {
		needs[[2]string{"wait", key}] = map[string]any{"label": nil, "for": "quiet"}
	}
	return needs
}()

// parityValues is a value of the form the CLI parses, where a word would not do.
var parityValues = map[string]any{
	"--region":                []any{"0,0,100,100"},
	"--ignore":                []any{"0,0,10,10"},
	"--pixel":                 []any{"10,10=FFFFFF"},
	"--status-bar-time":       "9:41",
	"--location":              "27.7,85.3",
	"--max-tests-per-session": "auto",
	"--until":                 "first-ui",
	"--hz":                    30,
	"--time-scale":            2,
	"--ms":                    100,
	"--out":                   "out/frames",
	"--junit":                 "out/junit.xml",
	"--output":                "out/flow",
	"--url":                   "https://example.test",
	"--count":                 2,
	"--after":                 "1s",
}

// parityByType is a required argument's value by its declared type.
var parityByType = map[string]any{
	"string": "demo", "integer": 1, "number": 1, "boolean": true, "true": true, "string[]": []any{"demo"},
	"Point": map[string]any{"x": 1, "y": 1}, "Appearance": "dark", "TapTarget": "OK", "ForkEnds": "run", "WaitFor": "quiet",
	"LocationAction": "route", "MotionAction": "set", "CameraAction": "set", "BluetoothAction": "on", "FaceIdAction": "enroll", "Posture": "half", "TaskKind": "refresh",
	"TextSize": "large", "OnOff": "on", "NetFailure": "offline", "unknown": map[string]any{"a": 1}, "{ [name: string]: string }": map[string]any{"X-Try": "1"},
}

// paritySample is a value of declared (the method's type) that the CLI parses for flag.
func paritySample(t *testing.T, flag string, declared any) any {
	t.Helper()
	if value, ok := parityValues[flag]; ok {
		return value
	}
	if union, ok := declared.([]any); ok {
		first := fmt.Sprint(union[0])
		if strings.HasPrefix(first, `"`) || first[0] >= '0' && first[0] <= '9' {
			var value any
			if err := json.Unmarshal([]byte(first), &value); err != nil {
				t.Fatalf("%s: %v", first, err)
			}
			return value
		}
		declared = first
	}
	value, ok := parityByType[fmt.Sprint(declared)]
	if !ok {
		t.Fatalf("no sample of type %v for %s: add it to parityByType", declared, flag)
	}
	return value
}

// parityShapes is a method's declared argument shapes: one object, or a list of overloads.
func parityShapes(raw any) []map[string]any {
	switch shape := raw.(type) {
	case []any:
		var shapes []map[string]any
		for _, one := range shape {
			if m, ok := one.(map[string]any); ok {
				shapes = append(shapes, m)
			}
		}
		return shapes
	case map[string]any:
		return []map[string]any{shape}
	}
	return []map[string]any{{}}
}

func parityBroker(t *testing.T, caller Caller, runID string, token runjson.Object) *Broker {
	t.Helper()
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: runID, Device: "d2", Token: token, State: t.TempDir()})
	if err != nil {
		t.Fatalf("NewBroker: %v", err)
	}
	return b
}

// stageFile writes a small flow at path, as a caller stages one in its script folder before test.flow runs it.
func stageFile(t *testing.T, path string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte("appId: demo\n---\n- launchApp\n"), 0o600); err != nil {
		t.Fatal(err)
	}
}

func parityEnvelope(t *testing.T, door map[string]any) string {
	t.Helper()
	text, err := json.Marshal(door)
	if err != nil {
		t.Fatal(err)
	}
	return string(text)
}

// parityGrammar checks argv against the CLI's grammar (schema.Commands): the verb and its action resolve, each long flag is
// one of theirs or the root's, a flag that takes a value has one of its type and among its choices. Python ran the CLI's own
// parser here; codemode may not import cli/argparse (archtest TestOuterRingImports), so this walks the same catalog.
func parityGrammar(catalog *schema.Catalog, argv []string) error {
	if len(argv) == 0 {
		return fmt.Errorf("no verb")
	}
	grammars := []*schema.Grammar{&catalog.Root}
	verb := catalog.Parser(argv[0])
	if verb == nil {
		return fmt.Errorf("%s: no such verb", argv[0])
	}
	grammars = append(grammars, verb)
	name := argv[0]
	for i := 1; i < len(argv); i++ {
		word := argv[i]
		if word == "--" {
			return nil
		}
		if !strings.HasPrefix(word, "--") {
			if action := catalog.Parser(name + " " + word); action != nil && !strings.Contains(name, " ") {
				name += " " + word
				grammars = append(grammars, action)
			}
			continue
		}
		flag, value, inline := strings.Cut(word, "=")
		argument := parityFlag(grammars, flag)
		if argument == nil {
			return fmt.Errorf("%s: %s takes no %s", strings.Join(argv, " "), name, flag)
		}
		switch argument.Action {
		case "storetrue", "storefalse", "storeconst", "appendconst", "count", "help", "version":
			if inline {
				return fmt.Errorf("%s takes no value", flag)
			}
			continue
		}
		if !inline {
			if i+1 >= len(argv) || argv[i+1] == "--" {
				return fmt.Errorf("%s needs a value", flag)
			}
			i++
			value = argv[i]
		}
		if err := parityValue(argument, flag, value); err != nil {
			return err
		}
		if argument.Nargs.Pattern == "+" || argument.Nargs.Pattern == "*" {
			for i+1 < len(argv) && !strings.HasPrefix(argv[i+1], "-") {
				i++
			}
		}
	}
	return nil
}

func parityFlag(grammars []*schema.Grammar, flag string) *schema.Argument {
	for i := len(grammars) - 1; i >= 0; i-- {
		for _, argument := range grammars[i].Arguments {
			if slices.Contains(argument.Flags, flag) {
				return argument
			}
		}
	}
	return nil
}

func parityValue(argument *schema.Argument, flag, value string) error {
	switch argument.Type {
	case "int":
		if _, err := strconv.Atoi(value); err != nil {
			return fmt.Errorf("%s %q: not an integer", flag, value)
		}
	case "float":
		if _, err := strconv.ParseFloat(value, 64); err != nil {
			return fmt.Errorf("%s %q: not a number", flag, value)
		}
	}
	if len(argument.Choices) == 0 {
		return nil
	}
	for _, choice := range argument.Choices {
		var text string
		if json.Unmarshal(choice, &text) == nil && text == value || string(choice) == value {
			return nil
		}
	}
	return fmt.Errorf("%s %q: not one of its choices", flag, value)
}

// FlagsReachTheCli: each option of a method that calls the CLI puts its flag on the CLI's command line, and the CLI's grammar
// takes that line.
func TestParityEveryOptionIsOnTheCommandLine(t *testing.T) {
	paths, operations, _ := parityCatalog(t)
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	// found_by: a run show of the device's own last run, which an agent's run list reads first (agent_runs)
	caller := &fakeCaller{reply: func([]string) jsonValue {
		return runjson.Object{"ok": true, "state": "ready", "devices": []any{}, "found_by": "this device's last session"}
	}}
	checked := 0
	for _, path := range paths {
		agent := operations[path].Agent
		if agent == nil || parityPending[path] != "" || parityNotACLICall[agent.Custom] {
			continue
		}
		shapes := parityShapes(agent.Args)
		if len(shapes) == 0 {
			t.Fatalf("%s declares no argument shape", path)
		}
		declared, required := map[string]any{}, map[string]any{}
		for _, shape := range shapes {
			for key, value := range shape {
				declared[strings.TrimSuffix(key, "?")] = value
			}
		}
		for key, value := range shapes[0] {
			if !strings.HasSuffix(key, "?") {
				required[key] = value
			}
		}
		keys := make([]string, 0, len(agent.Options))
		for key := range agent.Options {
			keys = append(keys, key)
		}
		slices.Sort(keys)
		for _, key := range keys {
			flag, ok := agent.Options[key].(string)
			if !ok {
				continue
			}
			name := "--" + strings.ReplaceAll(strings.TrimPrefix(flag, "!"), "_", "-")
			var value any = false
			if !strings.HasPrefix(flag, "!") {
				value = paritySample(t, name, declared[key])
			}
			options := map[string]any{}
			for k, v := range required {
				options[k] = paritySample(t, k, v)
			}
			for _, more := range []map[string]any{parityNeeds[path], parityOptionNeeds[[2]string{path, key}], {key: value}} {
				for k, v := range more {
					options[k] = v
				}
			}
			for k, v := range options {
				if v == nil {
					delete(options, k)
				}
			}
			before := len(caller.made())
			b := parityBroker(t, caller, "parity", nil)
			if file, ok := options["file"].(string); ok && path == "test flow" {
				stageFile(t, filepath.Join(b.opts.State, "code-mode-files", file))
			}
			reply := mcpHandle(t, b, parityEnvelope(t, map[string]any{"op": "device", "args": map[string]any{"path": agent.Path, "options": options}}))
			made := caller.made()
			if len(made) == before {
				t.Errorf("%s %s: no CLI call: %s", path, key, runjson.Encode(reply))
				continue
			}
			checked++
			argv := made[len(made)-1][3:]
			if !slices.ContainsFunc(argv, func(word string) bool { return word == name || strings.HasPrefix(word, name+"=") }) {
				t.Errorf("%s %s: %s is not on %q", path, key, name, argv)
			}
			if err := parityGrammar(&catalog, argv); err != nil {
				t.Errorf("%s %s: the CLI's grammar refuses %q: %v", path, key, argv, err)
			}
		}
	}
	if checked < 50 {
		t.Fatalf("only %d options reached the CLI: the catalog walk is broken", checked)
	}
}

// parityPinnedTokens is the one exception: an option that sends exactly one token of a CLI-only flag, {(path, flag): (option, token)}.
var parityPinnedTokens = map[[2]string][2]string{{"up", "--variant"}: {"park", "nopark"}}

// parityDoorNeeds is the arguments each door needs before the flag under test.
var parityDoorNeeds = map[string]map[string]any{
	"up":          {"app": "demo"},
	"tap":         {"target": "OK"},
	"type":        {"text": "hi"},
	"key":         {"name": "home"},
	"swipe":       {"x1": 1, "y1": 1, "x2": 2, "y2": 2},
	"wait":        {"label": "OK"},
	"net.probe":   {"url": "https://e.test"},
	"test.flow":   {"file": "f.yaml"},
	"state.clear": {"app": "demo"},
	"test.xctest": {"project": "p"},
	"app.remove":  {"name": "demo"},
}

// parityPinned is a delegated token's policy: drive and install on d2.
func parityPinned() runjson.Object { return mcpToken([]any{"drive", "install"}, "d2") }

func parityCamel(flag string) string {
	words := strings.Split(strings.TrimPrefix(flag, "--"), "-")
	for i := 1; i < len(words); i++ {
		if words[i] != "" {
			words[i] = strings.ToUpper(words[i][:1]) + words[i][1:]
		}
	}
	return strings.Join(words, "")
}

func parityWith(base map[string]any, key string, value any) map[string]any {
	out := map[string]any{}
	for k, v := range base {
		out[k] = v
	}
	out[key] = value
	return out
}

// parityDoorsCaller is the CLI the door checks talk to: a device that is up and a redacted log read.
func parityDoorsCaller() *fakeCaller {
	return &fakeCaller{reply: func([]string) jsonValue {
		return runjson.Object{"ok": true, "state": "ready", "devices": []any{runjson.Object{"device": "d2"}}, "lines": []any{}, "redacted": true}
	}}
}

// parityTokenArea points the token area (spool and conf) at a test folder, which a pinned token's broker reads.
func parityTokenArea(t *testing.T) {
	t.Helper()
	dir := t.TempDir()
	t.Setenv("FROSTLINE_SERVE_SPOOL", dir+"/spool")
	t.Setenv("FROSTLINE_SERVE_HOME", dir+"/conf")
	t.Setenv("FROSTLINE_SESSION", "")
}

// d.up park: false is the one option that reaches a CLI-only flag, and only with the token nopark: true or absent sends
// nothing, anything else is a typed refusal before any call (root 12-13 ruling B).
func TestParityAPinnedTokenSendsOnlyItsToken(t *testing.T) {
	paths, operations, _ := parityCatalog(t)
	agents := map[string]*parityAgent{}
	for _, path := range paths {
		if agent := operations[path].Agent; agent != nil {
			agents[agent.Path] = agent
		}
	}
	for pathFlag, keyToken := range parityPinnedTokens {
		path, flag, key, token := pathFlag[0], pathFlag[1], keyToken[0], keyToken[1]
		agent, ok := agents[path]
		if !ok {
			t.Fatalf("no agent operation %s", path)
		}
		reaching := map[string]any{}
		for k, v := range agent.Options {
			if text, ok := v.(string); ok {
				if name, _, _ := strings.Cut(strings.TrimPrefix(text, "!"), "="); name == flag[2:] {
					reaching[k] = text
				}
			}
		}
		if want := map[string]any{key: "!" + flag[2:] + "=" + token}; !jsonEqual(t, reaching, want) {
			t.Errorf("%s %s: options reaching it %v, want %v", path, flag, reaching, want)
		}
	}
	var sent []any
	for _, value := range []any{false, true, nil, "nopark", 0} {
		caller := parityDoorsCaller()
		b := parityBroker(t, caller, "pinned", nil)
		options := map[string]any{"app": "demo"}
		if value != nil {
			options["park"] = value
		}
		reply := mcpHandle(t, b, parityEnvelope(t, map[string]any{"op": "device", "args": map[string]any{"path": "up", "options": options}}))
		made := caller.made()
		if len(made) == 0 {
			sent = append(sent, reply["error"])
			continue
		}
		words := []any{}
		for _, word := range made[len(made)-1][3:] {
			if strings.HasPrefix(word, "--variant") || word == "nopark" {
				words = append(words, word)
			}
		}
		sent = append(sent, words)
	}
	want := []any{[]any{"--variant=nopark"}, []any{}, []any{}, "usage", "usage"}
	if !jsonEqual(t, sent, want) {
		t.Fatalf("sent %v, want %v", sent, want)
	}
}

// CliOnlyFlagsNeverReachTheCli: the refusals themselves, not only the bookkeeping: a CLI-only flag reaches no command line
// through any door, with no token and with a pinned one.
func TestParityNoDoorPutsACliOnlyFlagOnTheCommandLine(t *testing.T) {
	parityTokenArea(t)
	paths, operations, _ := parityCatalog(t)
	tried := 0
	for _, path := range paths {
		agent := operations[path].Agent
		if agent == nil {
			continue
		}
		flags := make([]string, 0, len(agent.CliOnlyFlags))
		for flag := range agent.CliOnlyFlags {
			flags = append(flags, flag)
		}
		slices.Sort(flags)
		for _, flag := range flags {
			word := strings.TrimPrefix(flag, "--")
			base := parityDoorNeeds[agent.Path]
			var doors []map[string]any
			keys := []string{parityCamel(flag), strings.ReplaceAll(word, "-", "_"), word, flag}
			slices.Sort(keys)
			for _, key := range slices.Compact(keys) {
				for _, value := range []any{"x", true} {
					doors = append(doors, map[string]any{"op": "device", "args": map[string]any{"path": agent.Path, "options": parityWith(base, key, value)}})
				}
			}
			for _, holder := range []string{"flags", "options", "opts"} {
				doors = append(doors, map[string]any{"op": "device",
					"args": map[string]any{"path": agent.Path, "options": parityWith(base, holder, map[string]any{word: "x"})}})
			}
			if raw := cmpOr(agent.Direct, agent.Custom, agent.Route); raw != "" {
				doors = append(doors, map[string]any{"op": raw, "args": parityWith(base, parityCamel(flag), "x")},
					map[string]any{"op": raw, "args": parityWith(base, "flags", map[string]any{word: "x"})})
			}
			if agent.Fanout {
				doors = append(doors, map[string]any{"op": "group", "args": map[string]any{"path": agent.Path,
					"options": parityWith(base, parityCamel(flag), true), "devices": []any{"d2"}}})
			}
			for _, token := range []runjson.Object{nil, parityPinned()} {
				for _, door := range doors {
					envelope := parityEnvelope(t, door)
					caller := parityDoorsCaller()
					mcpHandle(t, parityBroker(t, caller, "doors", token), envelope)
					tried++
					for _, argv := range caller.made() {
						if slices.ContainsFunc(argv, func(w string) bool { return w == flag || strings.HasPrefix(w, flag+"=") }) {
							t.Errorf("%s %s (token %v): %s put it on %q", path, flag, token != nil, envelope, argv)
						}
					}
				}
			}
		}
	}
	if tried < 100 {
		t.Fatalf("only %d doors tried: the catalog walk is broken", tried)
	}
}

func cmpOr(values ...string) string {
	for _, value := range values {
		if value != "" {
			return value
		}
	}
	return ""
}

// A word or text option on the catalog's generic path refuses a value that starts with --, before any call (kinds W and T; the
// hand-translated ones attach their value with =).
func TestParityATextOptionNeverTakesAFlag(t *testing.T) {
	paths, operations, routes := parityCatalog(t)
	tried := 0
	for _, path := range paths {
		operation := operations[path]
		agent := operation.Agent
		if agent == nil {
			continue
		}
		hand, _ := argKeys(cmpOr(agent.Direct, agent.Custom))
		kinds := map[string]string{}
		for name := range operation.Routes {
			for flag, kind := range routes[name].Flags {
				kinds[flag] = kind
			}
		}
		keys := make([]string, 0, len(agent.Options))
		for key := range agent.Options {
			keys = append(keys, key)
		}
		slices.Sort(keys)
		for _, key := range keys {
			flag, ok := agent.Options[key].(string)
			if !ok || slices.Contains(strings.Fields(hand), key) {
				continue
			}
			kind := kinds["--"+flag]
			if strings.HasPrefix(kind, "L") && (agent.Path != "up" || key != "appArgs") {
				// free text that may start with --: only the app's own arguments, bound with =
				t.Errorf("%s %s: kind %s takes free text; only up appArgs may", agent.Path, key, kind)
			}
			if kind != "W" && kind != "T" {
				continue
			}
			caller := parityDoorsCaller()
			b := parityBroker(t, caller, "doors", nil)
			envelope := parityEnvelope(t, map[string]any{"op": "device",
				"args": map[string]any{"path": agent.Path, "options": parityWith(parityDoorNeeds[agent.Path], key, "--x")}})
			tried++
			if reply := mcpHandle(t, b, envelope); reply["ok"] == true {
				t.Errorf("%s %s: --x was taken: %s", agent.Path, key, runjson.Encode(reply))
			}
			if made := caller.made(); len(made) > 0 {
				t.Errorf("%s %s: a refusal still called the CLI: %q", agent.Path, key, made)
			}
		}
	}
	if tried == 0 {
		t.Fatal("no word or text option tried: the catalog walk is broken")
	}
}
