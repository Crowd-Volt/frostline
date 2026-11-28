package rn

import (
	"errors"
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
