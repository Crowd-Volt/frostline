package rn

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"reflect"
	"strings"
	"testing"
	"time"
)

func TestParseWordsTakesOptionsAnywhereAndBothForms(t *testing.T) {
	flags, err := parseWords([]string{"MyApp", "--port", "8081", "--forward=3000", "--attach", "--forward", "4000"}, []string{"--port", "--forward"}, []string{"--attach"})
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(flags.words, []string{"MyApp"}) || !flags.on["--attach"] || !reflect.DeepEqual(flags.values["--forward"], []string{"3000", "4000"}) {
		t.Fatalf("flags %+v", flags)
	}
	for _, bad := range [][]string{{"--nope"}, {"--port"}, {"--attach=1"}} {
		if _, err = parseWords(bad, []string{"--port"}, []string{"--attach"}); !errors.Is(err, ErrUsage) {
			t.Errorf("%v: %v", bad, err)
		}
	}
	if _, _, err = (&verbFlags{values: map[string][]string{"--port": {"70000"}}}).number("--port", 1, 65535); !errors.Is(err, ErrUsage) {
		t.Errorf("a port above 65535: %v", err)
	}
}

func TestResolveUpMergesTheProjectFileUnderTheCommandLine(t *testing.T) {
	dir := t.TempDir()
	writeFile(t, dir+"/.frostline.yaml", "app: FromFile\nmetro: 8090\nforward: [3000, 4000]\nready_label: Home\n")
	e := &Env{Cwd: dir}
	o := &Options{}
	if err := e.resolveUp(o, false, false); err != nil {
		t.Fatal(err)
	}
	if o.App != "FromFile" || o.Port != 8090 || o.WaitFor != "Home" || !reflect.DeepEqual(o.Forward, []int{3000, 4000}) || o.ConfigPath == "" {
		t.Fatalf("options %+v", o)
	}
	o = &Options{App: "Mine", Port: 8081, WaitFor: "Search", Forward: []int{5000}}
	if err := e.resolveUp(o, true, true); err != nil || o.App != "Mine" || o.Port != 8081 || o.WaitFor != "Search" || !reflect.DeepEqual(o.Forward, []int{5000}) {
		t.Fatalf("the command line must win: %+v %v", o, err)
	}
	for _, tc := range []struct {
		want string
		o    Options
	}{
		{"is the Metro port", Options{App: "A", Port: 8081, Forward: []int{8081}}},
		{"listed twice", Options{App: "A", Port: 8081, Forward: []int{3000, 3000}}},
		{"at most 7", Options{App: "A", Port: 8081, Forward: []int{1, 2, 3, 4, 5, 6, 7, 8}}},
	} {
		if err := e.resolveUp(&tc.o, true, true); err == nil || !strings.Contains(err.Error(), tc.want) {
			t.Errorf("%+v: %v", tc.o, err)
		}
	}
	if err := (&Env{Cwd: t.TempDir()}).resolveUp(&Options{}, false, false); err == nil || !strings.Contains(err.Error(), "name the app") {
		t.Errorf("no app anywhere: %v", err)
	}
}

func TestAppArgsPointTheAppAtTheFrontAndRefuseSecretsInURLs(t *testing.T) {
	args, err := appArgs("127.150.2.3:8081", []string{"--flag", "ready"})
	if err != nil {
		t.Fatal(err)
	}
	if args[0] != "--app-arg=-RCT_jsLocation" || args[1] != "--app-arg=127.150.2.3:8081" || args[3] != "--app-arg=http://127.150.2.3:8081" || args[len(args)-1] != "--app-arg=ready" {
		t.Fatalf("args %q", args)
	}
	for _, bad := range []string{"https://user:pw@host/x", "--url=https://host/x?token=1", "https://host/x#frag"} {
		if _, err = appArgs("a:1", []string{bad}); err == nil {
			t.Errorf("%q was accepted", bad)
		}
	}
	if _, err = appArgs("a:1", []string{"https://host/path"}); err != nil {
		t.Errorf("a plain URL: %v", err)
	}
}

func TestValidUpOptions(t *testing.T) {
	if err := ValidUpOptions([]string{"--variant=alert", "--clear-state"}); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{"--app-arg=x", "--secrets=a", "--secret-arg=b", "--json", "-x", "variant", "--Variant"} {
		if err := ValidUpOptions([]string{bad}); err == nil {
			t.Errorf("%q was accepted", bad)
		}
	}
}

func TestKeeperArgsCarryEverythingResolved(t *testing.T) {
	o := &Options{App: "MyApp", Port: 8081, Host: "127.0.0.1", Minutes: 9, WaitFor: "Home", Forward: []int{3000}, AppArgs: []string{"a"},
		UpOptions: []string{"--variant=x"}, PrewarmLimit: 400 * time.Second, ConfigPath: "/p/.frostline.yaml"}
	want := []string{"rn", "up", "MyApp", "--port", "8081", "--host", "127.0.0.1", "--minutes", "9", "--keeper", "--wait-for", "Home", "--forward", "3000",
		"--app-arg=a", "--up-option=--variant=x", "--prewarm-limit", "400", "--config-path", "/p/.frostline.yaml"}
	if got := keeperArgs(o); !reflect.DeepEqual(got, want) {
		t.Fatalf("got %q", got)
	}
}

func writeFile(t *testing.T, path, text string) {
	t.Helper()
	if err := writePrivateText(path, text); err != nil {
		t.Fatal(err)
	}
}

// The adapter's app is a positional word of the keeper's command line: one that reads as an option, and minutes outside
// what `rn up --minutes` takes, are refused before any keeper starts.
func TestAdapterRefusesAnAppOrMinutesTheCommandLineWouldNot(t *testing.T) {
	for _, test := range []struct {
		name, request, want string
	}{
		{"option as app", `{"action":"up","app":"--forward=22"}`, "app must be an app name"},
		{"short option as app", `{"action":"up","app":"-x"}`, "app must be an app name"},
		{"no app", `{"action":"up"}`, "app must be an app name"},
		{"path as app", `{"action":"up","app":"../x"}`, "app must be an app name"},
		{"negative minutes", `{"action":"up","app":"MyApp","minutes":-1}`, "minutes must be 1 to 1440"},
		{"too many minutes", `{"action":"up","app":"MyApp","minutes":1441}`, "minutes must be 1 to 1440"},
	} {
		t.Run(test.name, func(t *testing.T) {
			var out bytes.Buffer
			home := t.TempDir()
			e := &Env{Home: home, Cwd: home, Device: "d1", IO: IO{Stdin: strings.NewReader(test.request), Stdout: &out, Stderr: io.Discard}}
			if code := e.runAdapter(t.Context()); code == 0 || !strings.Contains(out.String(), test.want) {
				t.Fatalf("exit %d: %s", code, out.String())
			}
		})
	}
	for _, request := range []adapterRequest{{App: "MyApp"}, {App: "My App 2.dev", Minutes: 1440}, {App: "a", Minutes: 1}} {
		if err := request.validate(); err != nil {
			t.Errorf("%q %d: %v", request.App, request.Minutes, err)
		}
	}
}

// The adapter is a hidden step: `frostline rn adapter` is an unknown subcommand, and so is the old hidden push.
func TestAdapterIsOnlyAHiddenStep(t *testing.T) {
	for _, verb := range []string{"adapter", "_rn-push", StepAdapter} {
		if _, err := Run(t.Context(), &Env{}, []string{verb}); !errors.Is(err, ErrUsage) || !strings.Contains(err.Error(), "unknown rn subcommand") {
			t.Errorf("%s: %v", verb, err)
		}
	}
}

// Every rn subcommand answers JSON, so each takes the front's global switches, before or after its own words: 4.38.7 refused
// `rn status --json` with "rn status takes no arguments".
func TestEverySubcommandTakesTheGlobalSwitches(t *testing.T) {
	t.Setenv("XDG_STATE_HOME", t.TempDir())
	answered := func(args ...string) {
		t.Helper()
		var out bytes.Buffer
		// the front `down` calls is this test binary as the fake front; stdin is the adapter's request
		e := &Env{JSON: true, Home: t.TempDir(), Device: "d1", Cwd: t.TempDir(), IO: IO{Stdin: strings.NewReader("{}"), Stdout: &out, Stderr: io.Discard},
			CLI: CLI{Argv: []string{os.Args[0]}, Env: append(os.Environ(), "RN_FAKE_FRONT=1", "RN_FAKE_DIR="+t.TempDir())}, Step: true}
		if _, err := Run(t.Context(), e, args); err != nil {
			t.Fatalf("%v: %v", args, err)
		}
		var answer map[string]any
		if err := json.Unmarshal(out.Bytes(), &answer); err != nil || answer["ok"] == nil {
			t.Fatalf("%v answered %q: %v", args, out.String(), err)
		}
	}
	for _, global := range []string{"--json", "--quiet", "--verbose", "-q", "-v"} {
		for _, verb := range []string{"status", "down", "reload", StepAdapter} {
			answered(verb, global)
			answered(global, verb)
		}
		// up and push have options of their own: the global switch is neither an unknown option nor an app name. What they
		// refuse here is the next thing on the line.
		for _, tc := range []struct {
			want string
			args []string
		}{
			{"--port takes a whole number", []string{"up", "MyApp", global, "--port", "x"}},
			{"rn up takes one app name", []string{"up", global, "One", "Two"}},
			{"rn push takes one app name", []string{"push", global, "One", "Two"}},
			{"unknown option --stage-only", []string{"push", "MyApp", global, "--stage-only"}},
		} {
			if _, err := Run(t.Context(), &Env{Step: true}, tc.args); !errors.Is(err, ErrUsage) || !strings.Contains(err.Error(), tc.want) {
				t.Errorf("%v: %v", tc.args, err)
			}
		}
		// A word that is not a global switch is still refused.
		for _, verb := range []string{"status", "down", StepAdapter} {
			if _, err := Run(t.Context(), &Env{Step: true}, []string{verb, global, "extra"}); !errors.Is(err, ErrUsage) || !strings.Contains(err.Error(), "takes no arguments") {
				t.Errorf("%s %s extra: %v", verb, global, err)
			}
		}
	}
	flags, err := parseWords([]string{"MyApp", "--app-arg", "--json", "--json"}, []string{"--app-arg"}, nil)
	if err != nil || !reflect.DeepEqual(flags.values["--app-arg"], []string{"--json"}) || !reflect.DeepEqual(flags.words, []string{"MyApp"}) {
		t.Errorf("an option's value is not a global switch: %+v %v", flags, err)
	}
}
