package pyruntime

import (
	"slices"
	"testing"

	"frostline/ports"
)

func text(s string) *string { return &s }

// A launch's typed fields are the words of the runtime's `up`: `--flag=value` (a value that starts with `-` is still a value), a
// switch only when true, arguments in their order, the one positional after `--`.
func TestALaunchIsTheWordsOfItsUp(t *testing.T) {
	yes, no, ten, slow := true, false, int64(10), 1.5
	got, err := launchWords(&ports.BootSpec{
		Target: text("Demo"), Minutes: &ten, NoWait: &yes, Doctor: &no, Timeout: &slow, Location: text("-33.86,151.2"), FromDevice: text("d1"),
		AppArg: []ports.BootArg{{Text: text("-AppleLanguages")}, {Secret: text("tok")}, {Text: text("x")}}, SecretEnv: []string{"A=b"},
		AppPath: "/never/a/word", Secrets: map[string]string{"b": "never-a-word"},
	}, "app_path", "secrets")
	if err != nil {
		t.Fatal(err)
	}
	want := []string{"--app-arg=-AppleLanguages", "--secret-arg=tok", "--app-arg=x", "--from=d1", "--location=-33.86,151.2", "--minutes=10", "--no-wait",
		"--secret-env=A=b", "--timeout=1.5", "--", "Demo"}
	if !slices.Equal(got, want) {
		t.Fatalf("words\n got %q\nwant %q", got, want)
	}
}

func TestARelaunchIsTheWordsOfItsRelaunch(t *testing.T) {
	yes := true
	got, err := launchWords(&ports.RelaunchSpec{ClearState: &yes, Reset: []string{"a", "b"}, Until: text("ready"), AppOnly: &yes, AppPath: "/x"}, "app_path")
	if err != nil {
		t.Fatal(err)
	}
	want := []string{"--app-only", "--clear-state", "--reset=a", "--reset=b", "--until=ready"}
	if !slices.Equal(got, want) {
		t.Fatalf("words %q, want %q", got, want)
	}
}
