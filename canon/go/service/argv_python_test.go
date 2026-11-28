package service

import (
	"bytes"
	"encoding/json"
	"fmt"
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
		{argv: []string{"push-file", "--to=files", "--", "Demo Café", "/source dir/資料.bin", "dest dir/é.bin"},
			device: "d1", wantKey: "to", want: "files"},
		{argv: []string{"push-file", "--to=home", "--", "Demo Café", "-", "Documents/Fichier é"}, device: "d1", wantKey: "source", want: "-"},
		{argv: []string{"flow", "--dry-run", "--env=ID=--solo", "--", "/flows/étapes.yaml"}, device: "d1", wantKey: "dry_run", want: true},
		{argv: []string{"flow", "--env=A=--run-owner-only", "--env=B=--solo", "--env=C=--json", "--env=D=-v",
			"--env-file=/private one/é.env", "--env-file=/private two/資料.env", "--output=/out dir/報告", "--variant=--", "--", "/flow dir/étapes.yaml"},
			device: "d1", wantKey: "env", want: []any{"A=--run-owner-only", "B=--solo", "C=--json", "D=-v"}},
		{argv: []string{"logs", "--grep=--run-owner-only"}, device: "d1", wantKey: "grep", want: "--run-owner-only"},
		{argv: []string{"logs", "--grep=--", "--run=--json"}, device: "d1", wantKey: "grep", want: "--"},
		{argv: []string{"logs", "--grep=échec de démarrage", "--service=-v"}, device: "d1", wantKey: "grep", want: "échec de démarrage"},
		{argv: []string{"status", "--deadline=2.5"}, device: "d1", wantKey: "hard_timeout", want: 2.5},
		{argv: []string{"test", "--list", "--target=--device=evil", "--name=--", "--junit=/out dir/Résultats.xml",
			"--same-path=/private dir/é=/original dir/é", "--same-path=/private other/資料=--solo",
			"--path-alias=/original dir/é=/private dir/é", "--path-alias=--json=/private other/資料", "--", "/Products dir/測試"},
			wantKey: "target_name", want: "--device=evil"},
		{argv: []string{"test", "--list", "--target=-v", "--", "/Products dir/測試"}, device: "d1", wantKey: "target_name", want: "-v"},
		{argv: []string{"record", "--background", "--seconds=5", "--", "/takes/étape"}, device: "d1", wantKey: "background", want: true},
		{argv: []string{"record", "--background", "--element=--device=evil", "--owner=--solo", "--", "/take dir/記録"},
			device: "d1", wantKey: "owner", want: "--solo"},
		{argv: []string{"record", "--element=--", "--owner=--json", "--", "/take dir/é"}, device: "d1", wantKey: "element", want: "--"},
		{argv: []string{"record", "--background", "--element=-v", "--owner=--", "--", "/take dir/é"}, device: "d1", wantKey: "owner", want: "--"},
		{argv: []string{"record", "--stop", "--", "/take dir/記録"}, device: "d1", wantKey: "stop", want: true},
		{argv: []string{"record", "--status", "--", "/take dir/é"}, device: "d1", wantKey: "status", want: true},
		{argv: []string{"forward", "ls"}, device: "d1", wantKey: "action", want: "ls"},
		{argv: []string{"forward", "address", "--id=--device=evil"}, device: "d1", wantKey: "id", want: "--device=evil"},
		{argv: []string{"devices", "--", "types"}, device: "d1", owner: true, wantKey: "action", want: "types"},
		{argv: []string{"devices", "--all"}, device: "d1", wantKey: "all", want: true},
		{argv: []string{"ps", "--deadline=2.5"}, wantKey: "hard_timeout", want: 2.5},
		{argv: []string{"multitouch", "--surprise-key=--", "/gesture.json"}, device: "d1", wantKey: "surprise_key", want: "--"},
		{argv: []string{"multitouch", "--keep-target=--device=evil", "/gesture.json"}, device: "d1", wantKey: "keep_target", want: []any{"--device=evil"}},
		{argv: []string{"tap", "--text=-x"}, wantKey: "text", want: "-x"},
		{argv: []string{"tap", "@e2~s1"}, device: "d1", owner: true, wantKey: "x", want: "@e2~s1"},
		{argv: []string{"tap", "--", "-5", "7"}, device: "d1", wantKey: "y", want: 7.0},
		{argv: []string{"up", "--", "/caller dir/Démo.app"}, device: "d1", wantKey: "target", want: "/caller dir/Démo.app"},
		{argv: []string{"relaunch", "--app=/caller dir/Démo.app", "--until=first-ui"}, device: "d1", wantKey: "app", want: "/caller dir/Démo.app"},
		{argv: []string{"relaunch", "--app=--device=evil"}, device: "d1", wantKey: "app", want: "--device=evil"},
		{argv: []string{"back", "--deadline=2.5"}, wantKey: "deadline", want: 2.5},
		{argv: []string{"down", "--deadline=2.5"}, wantKey: "deadline", want: 2.5},
		{argv: []string{"key", "--deadline=2.5"}, wantKey: "hard_timeout", want: 2.5},
		{argv: []string{"look", "--deadline=2.5"}, wantKey: "hard_timeout", want: 2.5},
		{argv: []string{"swipe", "--deadline=2.5"}, wantKey: "hard_timeout", want: 2.5},
		{argv: []string{"tap-label", "Continue", "--deadline=2.5"}, wantKey: "hard_timeout", want: 2.5},
		{argv: []string{"test", "--list", "--target=--device=evil", "--", "/Products"}, wantKey: "target_name", want: "--device=evil"},
		{argv: []string{"type", "--deadline=2.5"}, wantKey: "hard_timeout", want: 2.5},
		{argv: []string{"up", "--deadline=2.5"}, wantKey: "deadline", want: 2.5},
		{argv: []string{"wait", "--for", "ready", "--deadline=2.5"}, wantKey: "deadline", want: 2.5},
		{argv: []string{"wait-for", "Continue", "--deadline=2.5"}, wantKey: "deadline", want: 2.5},
		{argv: []string{"wait-stable", "--deadline=2.5"}, wantKey: "deadline", want: 2.5},
	}
	// version takes no arguments and Python answers it before its parser, so there is no argv to compare: only {} decodes.
	reviewed := map[string]bool{"version": true}
	var canonical, original bytes.Buffer
	canonicalArgv := make([]string, 0, len(cases))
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
		var prefix []string
		if c.owner {
			prefix = append(prefix, "--run-owner-only")
		}
		if c.device != "" {
			prefix = append(prefix, "--device", c.device)
		}
		asSent := append(append([]string{}, prefix...), parsed.Verb)
		asSent = append(asSent, canon...)
		if err := json.NewEncoder(&canonical).Encode(asSent); err != nil {
			t.Fatal(err)
		}
		if err := json.NewEncoder(&original).Encode(append(prefix, c.argv...)); err != nil {
			t.Fatal(err)
		}
		canonicalArgv = append(canonicalArgv, fmt.Sprintf("%q", asSent))
	}
	for name := range SchemaDecoders(cat) {
		if !reviewed[name] {
			t.Errorf("audited route %s has no Python argv oracle case", name)
		}
	}
	got := probeLegacyArgv(t, &canonical, len(cases))
	want := probeLegacyArgv(t, &original, len(cases))
	for i, c := range cases {
		for _, answer := range []legacyArgvAnswer{got[i], want[i]} {
			device := ""
			if answer.Device != nil {
				device = *answer.Device
			}
			if answer.Error != "" || device != c.device || answer.RunOwnerOnly != c.owner ||
				answer.Solo || !reflect.DeepEqual(answer.GFlags, map[string]bool{"json": false, "verbose": false, "quiet": false}) {
				t.Errorf("%s: unexpected Python global flags or parser error: %+v", canonicalArgv[i], answer)
			}
		}
		wantArgs := want[i].Args
		if !reflect.DeepEqual(wantArgs[c.wantKey], c.want) {
			t.Errorf("%q: original argv parsed %s=%#v, want %#v", c.argv, c.wantKey, wantArgs[c.wantKey], c.want)
		}
		if !reflect.DeepEqual(got[i].Args, wantArgs) {
			t.Errorf("%s: full parsed args differ\n canonical: %v\n original: %v", canonicalArgv[i], got[i].Args, wantArgs)
		}
	}
}

type legacyArgvAnswer struct {
	Device       *string         `json:"device"`
	GFlags       map[string]bool `json:"gflags"`
	Args         map[string]any  `json:"args"`
	Error        string          `json:"error"`
	RunOwnerOnly bool            `json:"run_owner_only"`
	Solo         bool            `json:"solo"`
}

func probeLegacyArgv(t *testing.T, lines *bytes.Buffer, count int) []legacyArgvAnswer {
	t.Helper()
	cmd := exec.CommandContext(t.Context(), "python3", "-B", "testdata/legacy_argv_oracle.py")
	cmd.Stdin = lines
	out, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	raw := strings.Split(strings.TrimSpace(string(out)), "\n")
	if len(raw) != count {
		t.Fatalf("%d answers for %d command lines", len(raw), count)
	}
	answers := make([]legacyArgvAnswer, count)
	for i, line := range raw {
		if err := json.Unmarshal([]byte(line), &answers[i]); err != nil {
			t.Fatalf("decode parser answer %d: %v", i, err)
		}
	}
	return answers
}
