package service

import (
	"bytes"
	"encoding/json"
	"os/exec"
	"reflect"
	"strings"
	"testing"

	"frostline/cli/argparse"
)

// The canonical argv means to the real legacy CLI exactly what the typed call says: option-shaped values stay values (they
// never reach the CLI's raw scans for --device, --run-owner-only or --force), and only the call's own device and mark do.
func TestTheLegacyCLIReadsTheCanonicalArgvAsTheCallMeansIt(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	cat := catalog(t)
	cases := []struct {
		want    any
		device  string
		wantKey string
		argv    []string
		owner   bool
	}{
		{argv: []string{"tap", "--text=--device=evil"}, device: "d1", wantKey: "text", want: "--device=evil"},
		{argv: []string{"tap", "--text=--run-owner-only"}, device: "d1", wantKey: "text", want: "--run-owner-only"},
		{argv: []string{"tap", "--text=--force"}, device: "d1", wantKey: "text", want: "--force"},
		{argv: []string{"tap", "--text=--"}, device: "d1", wantKey: "text", want: "--"},
		{argv: []string{"screenshot", "-"}, device: "d1", wantKey: "path", want: "-"},
		{argv: []string{"add", "--name=--device=evil", "--", "/Demo.app"}, wantKey: "name", want: "--device=evil"},
		{argv: []string{"devices", "--", "types"}, device: "d1", owner: true, wantKey: "action", want: "types"},
		{argv: []string{"devices", "--all"}, device: "d1", wantKey: "all", want: true},
		{argv: []string{"multitouch", "--surprise-key=--", "/gesture.json"}, device: "d1", wantKey: "surprise_key", want: "--"},
		{argv: []string{"multitouch", "--keep-target=--device=evil", "/gesture.json"}, device: "d1", wantKey: "keep_target", want: []any{"--device=evil"}},
		{argv: []string{"tap", "--text=-x"}, wantKey: "text", want: "-x"},
		{argv: []string{"tap", "@e2~s1"}, device: "d1", owner: true, wantKey: "x", want: "@e2~s1"},
		{argv: []string{"tap", "--", "-5", "7"}, device: "d1", wantKey: "y", want: 7.0},
		{argv: []string{"back", "--deadline=2.5"}, wantKey: "deadline", want: 2.5},
		{argv: []string{"down", "--deadline=2.5"}, wantKey: "deadline", want: 2.5},
		{argv: []string{"key", "--deadline=2.5"}, wantKey: "hard_timeout", want: 2.5},
		{argv: []string{"look", "--deadline=2.5"}, wantKey: "hard_timeout", want: 2.5},
		{argv: []string{"swipe", "--deadline=2.5"}, wantKey: "hard_timeout", want: 2.5},
		{argv: []string{"tap-label", "Continue", "--deadline=2.5"}, wantKey: "hard_timeout", want: 2.5},
		{argv: []string{"type", "--deadline=2.5"}, wantKey: "hard_timeout", want: 2.5},
		{argv: []string{"up", "--deadline=2.5"}, wantKey: "deadline", want: 2.5},
		{argv: []string{"wait", "--for", "ready", "--deadline=2.5"}, wantKey: "deadline", want: 2.5},
		{argv: []string{"wait-for", "Continue", "--deadline=2.5"}, wantKey: "deadline", want: 2.5},
		{argv: []string{"wait-stable", "--deadline=2.5"}, wantKey: "deadline", want: 2.5},
	}
	reviewed := map[string]bool{}
	var lines bytes.Buffer
	expect := make([]map[string]any, 0, len(cases))
	for _, c := range cases {
		reviewed[c.argv[0]] = true
		parsed, err := argparse.Parse(cat, c.argv, argparse.Options{})
		if err != nil {
			t.Fatalf("%q: %v", c.argv, err)
		}
		canon, err := CanonicalArgv(cat, parsed.Verb, parsed.Args)
		if err != nil {
			t.Fatalf("%q: %v", c.argv, err)
		}
		full := []string{}
		if c.owner {
			full = append(full, "--run-owner-only")
		}
		if c.device != "" {
			full = append(full, "--device", c.device)
		}
		full = append(append(full, parsed.Verb), canon...)
		b, _ := json.Marshal(full) //nolint:errchkjson // strings
		lines.Write(append(b, '\n'))
		expect = append(expect, map[string]any{"device": c.device, "owner": c.owner, "key": c.wantKey, "want": c.want, "argv": full})
	}
	for name := range SchemaDecoders(cat) {
		if !reviewed[name] {
			t.Errorf("audited route %s has no Python argv oracle case", name)
		}
	}
	cmd := exec.CommandContext(t.Context(), "python3", "-B", "testdata/legacy_argv_oracle.py")
	cmd.Stdin = &lines
	out, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	got := strings.Split(strings.TrimSpace(string(out)), "\n")
	if len(got) != len(expect) {
		t.Fatalf("%d answers for %d command lines", len(got), len(expect))
	}
	for i, line := range got {
		var got struct {
			Device       *string        `json:"device"`
			Args         map[string]any `json:"args"`
			Error        string         `json:"error"`
			RunOwnerOnly bool           `json:"run_owner_only"`
		}
		if err := json.Unmarshal([]byte(line), &got); err != nil || got.Error != "" {
			t.Fatalf("%v: %v %s", expect[i]["argv"], err, got.Error)
		}
		e := expect[i]
		dev := ""
		if got.Device != nil {
			dev = *got.Device
		}
		if dev != e["device"] || got.RunOwnerOnly != e["owner"] || !reflect.DeepEqual(got.Args[e["key"].(string)], e["want"]) { //nolint:forcetypeassert // test table
			t.Errorf("%v: CLI saw device %q run_owner_only %v %s=%v; want %v", e["argv"], dev, got.RunOwnerOnly,
				e["key"], got.Args[e["key"].(string)], e) //nolint:forcetypeassert // test table
		}
	}
}
