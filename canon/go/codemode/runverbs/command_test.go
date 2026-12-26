package runverbs

import (
	"strings"
	"testing"

	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

func TestSafeCommand(t *testing.T) {
	for _, line := range []string{
		"frostline --device d1 wait 'two  spaces' --timeout 10", observe.SeeScreen().Said("d1").Next,
		nextstep.Frostline("tap", strings.Repeat("it's ", 40)).Said("d1").Next,
	} {
		if got, ok := SafeCommand(line, true); !ok || got != line {
			t.Errorf("%q became %q %v", line, got, ok)
		}
	}
	for name, line := range map[string]any{
		"a sentence": "frostline status, then retry", "two commands": "frostline look; frostline status", "a path of the machine": "frostline look --out /tmp/x.png",
		"a direction mark": "frostline tap 'a\u202eb'", "too long": "frostline tap " + strings.Repeat("a", commandMax), "a number": 7, "nothing": nil, "empty": "",
	} {
		if got, ok := SafeCommand(line, false); ok {
			t.Errorf("%s: %q", name, got)
		}
	}
	for _, line := range []string{"sudo frostline setup", "frostline up X --variant framestep"} {
		if _, ok := SafeCommand(line, true); ok {
			t.Errorf("a member sees %q", line)
		}
		if got, ok := SafeCommand(line, false); !ok || got != line {
			t.Errorf("the admin lost %q: %q", line, got)
		}
	}
}
