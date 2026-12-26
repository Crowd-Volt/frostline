package main

import (
	"encoding/json"
	"math/rand/v2"
	"os"
	"os/exec"
	"strings"
	"testing"

	"frostline/domain/nextstep"
)

// Random labels as an app could show them, through the writer, a real bash and the reader.
func TestLabelsThroughARealShell(t *testing.T) {
	pieces := []string{"a", "B", " ", "'", `"`, "`", "$", "$(id)", "${HOME}", "\\", "\n", "\t", "\r", "\x1b[31m", "\x07", "\u202e", "\u200b", "\u0085", "\u2028", "=", "=ls", "~", "~/x", "*", "?", "[a]",
		"{a,b}", "!", "!!", "#", "%", "^", "&", "|", ";", "<", ">", "(", ")", "-", "--", "--json", "--device", "   (", "\u00e9", "\U0001f600", "\xff", "\x00x"[1:], "$'", `\n`, `\047`, ",", "..."}
	r := rand.New(rand.NewPCG(7, 7)) //nolint:gosec // a test
	var labels []string
	for range 4000 {
		var b strings.Builder
		for range 1 + r.IntN(5) {
			b.WriteString(pieces[r.IntN(len(pieces))])
		}
		labels = append(labels, b.String())
	}
	labels = append(labels, pieces...)
	var script strings.Builder
	for _, label := range labels {
		script.WriteString("printf '%s\\0' " + nextstep.ShellWords([]string{"tap", label, "end"}) + "\n")
	}
	file := t.TempDir() + "/s"
	if err := os.WriteFile(file, []byte(script.String()), 0o600); err != nil {
		t.Fatal(err)
	}
	out, err := exec.CommandContext(t.Context(), "bash", file).Output() //nolint:gosec // a test
	if err != nil {
		t.Fatal(err)
	}
	words := strings.Split(strings.TrimSuffix(string(out), "\x00"), "\x00")
	bad := 0
	for i, label := range labels {
		if 3*i+2 >= len(words) || words[3*i+1] != label || words[3*i+2] != "end" {
			if bad++; bad <= 5 {
				t.Errorf("bash reads %q as %q", label, words[min(3*i+1, len(words)-1)])
			}
		}
	}
	bad = 0
	for _, label := range labels {
		line := nextstep.ShellWords([]string{"frostline", "tap", label})
		words, ok := nextstep.Read(line)
		if !ok || len(words) != 3 || words[2] != label {
			if bad++; bad <= 5 {
				t.Errorf("Read(%q) = %q, %v", line, words, ok)
			}
		}
		if on := nextstep.On(line, "d1"); on != nextstep.ShellWords([]string{"frostline", "--device", "d1", "tap", label}) && label != "--device" {
			t.Errorf("On(%q) = %q", line, on)
		}
		enc, _ := json.Marshal(line)
		answer := `{"ok":false,"message":` + string(enc) + `,"next":` + string(enc) + `}`
		got := nextstep.InAnswer([]byte(answer), func(c string) string { return nextstep.On(c, "d1") })
		var back map[string]any
		if json.Unmarshal(got, &back) != nil {
			t.Errorf("no JSON any more: %s", got)
		} else if strings.ToValidUTF8(line, "") == line && back["message"] != line {
			t.Errorf("the message was changed: %s", got)
		}
	}
	if bad > 0 {
		t.Errorf("%d of %d labels are read wrong", bad, len(labels))
	}
}
