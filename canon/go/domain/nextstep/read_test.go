package nextstep_test

import (
	"reflect"
	"slices"
	"testing"

	"frostline/domain/nextstep"
)

// What ShellWords writes is read back word by word, and nothing else is a command.
func TestReadIsTheOtherWayRoundOfShellWords(t *testing.T) {
	t.Parallel()
	for _, words := range [][]string{
		{"frostline", "look"}, {"frostline", "tap", "Don't `id` $HOME"}, {"frostline", "tap", ""}, {"frostline", "tap", "a\nb\t'\\\x1b"}, {"frostline", "tap", "it's\u202e 設定"},
		{"frostline", "wait", "two  spaces", "--timeout", "10"},
	} {
		line := nextstep.ShellWords(words)
		if got, ok := nextstep.Read(line); !ok || !slices.Equal(got, words) {
			t.Errorf("%s: %q %v, want %q", line, got, ok, words)
		}
	}
	for _, line := range []string{
		"", "frostline look; frostline status", "frostline look   (the labels)", "frostline wait 'Sign in", "frostline look && ls", "frostline look `id`",
		"frostline  look", " frostline look", "frostline look\n", "frostline tap \"$HOME\"", "frostline tap $'a",
	} {
		if words, ok := nextstep.Read(line); ok {
			t.Errorf("%q was read as %q", line, words)
		}
	}
}

func TestIsCommand(t *testing.T) {
	t.Parallel()
	for line, want := range map[string]bool{
		"frostline look": true, "frostline --device d1 wait 'Sign in, now' --timeout 10": true, "frostline tap OK,": true, "sudo frostline setup": true,
		"chmod a+rX '/a b'": true, "frostline --context box app list": true,
		"frostline look, then tap": false, "frostline look; frostline status": false, "ask the administrator": false, "status": false, "frostline up ...": false,
		"run frostline look": false, "": false,
	} {
		if got := nextstep.IsCommand(line); got != want {
			t.Errorf("%q: %v", line, got)
		}
	}
}

// The caller's folder has a space or a quote in its name, and the private one had none: the name goes into the words of the command.
func TestAPathIsPutIntoTheWordsOfACommand(t *testing.T) {
	t.Parallel()
	const private = "/var/lib/x/take-7"
	for line, want := range map[string]string{
		"frostline record analyze " + private + " --element Pay": `frostline record analyze '/home/me/it'"'"'s my take' --element Pay`,
		"frostline test flow " + private + "/a.yaml":             `frostline test flow '/home/me/it'"'"'s my take/a.yaml'`,
		"the take is in " + private + "; look at it":             "the take is in /home/me/it's my take; look at it",
		"frostline look": "frostline look",
	} {
		if got := nextstep.Renamed(line, private, "/home/me/it's my take"); got != want {
			t.Errorf("%s\nbecame %s\nwant   %s", line, got, want)
		}
	}
}

func TestATextOfAnotherHandIsCheckedAndNamed(t *testing.T) {
	t.Parallel()
	said := nextstep.Said{Next: "frostline status, then retry", Hint: "it is late", Or: []string{"frostline look", "frostline app list", "press it"}}
	want := nextstep.Said{Next: "frostline look", Hint: "it is late; frostline status, then retry; press it", Or: []string{"frostline app list"}}
	if got := said.Checked(); !reflect.DeepEqual(got, want) {
		t.Errorf("checked: %+v, want %+v", got, want)
	}
	want = nextstep.Said{Next: "frostline --device 'my phone' look", Hint: want.Hint, Or: []string{"frostline app list"}}
	if got := said.Checked().On("my phone"); !reflect.DeepEqual(got, want) {
		t.Errorf("on a phone: %+v, want %+v", got, want)
	}
	if got := want.On("d2"); !reflect.DeepEqual(got, want) {
		t.Errorf("it names a phone already: %+v", got)
	}
	through := nextstep.Said{Next: "frostline --device d1 look", Or: []string{"frostline --context other look", "frostline context ls", "sudo reboot"}}.Through("my box")
	if !reflect.DeepEqual(through, nextstep.Said{Next: "frostline --context 'my box' --device d1 look", Or: []string{"frostline --context other look", "frostline context ls", "sudo reboot"}}) {
		t.Errorf("through a context: %+v", through)
	}
}

func TestTheCommandsInAWrittenAnswer(t *testing.T) {
	t.Parallel()
	change := func(command string) string { return command + " <&>" }
	for line, want := range map[string]string{
		`{"message": "\"next\": a", "next": "b", "tree_next":"c", "or": ["d", "e"], "next_options":["f"], "hint": "g", "n": 1.50}` + "\n": `{"message": "\"next\": a", "next": "b <&>", "tree_next":"c <&>", "or": ["d <&>","e <&>"], "next_options":["f <&>"], "hint": "g", "n": 1.50}` + "\n",
		"  Next:  b\n":                 "  Next:  b <&>\n",
		"  Or:    b c\n":               "  Or:    b c <&>\n",
		"  Next  b":                    "  Next  b <&>",
		"\x1b[2mNext:\x1b[0m b\x1b[0m": "\x1b[2mNext:\x1b[0m b <&>\x1b[0m",
		"  Hint:  b\n":                 "  Hint:  b\n",
		"no step here\n":               "no step here\n",
		`{"next": 7}`:                  `{"next": 7}`,
	} {
		if got := string(nextstep.InAnswer([]byte(line), change)); got != want {
			t.Errorf("%q\nbecame %q\nwant   %q", line, got, want)
		}
	}
}

// What only a new start changes is said without the command that ends the phone: no answer knows who started it.
func TestStartAgainEndsNothing(t *testing.T) {
	t.Parallel()
	for _, how := range []string{"", "with --app-logs"} {
		said := nextstep.StartAgain(how).Said("d1")
		if said.Next != "frostline --device d1 status" || len(said.Or) != 0 || said.Hint == "" {
			t.Errorf("%q: %+v", how, said)
		}
	}
}
