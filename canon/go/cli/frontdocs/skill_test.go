package frontdocs

import (
	"bytes"
	"strings"
	"testing"

	"frostline/domain/nextstep"
	"frostline/schema"
)

// `mcp skill --refresh` under sudo writes nothing (root's HOME holds no agent's copies, and a member's must keep its owner),
// and says to run it as yourself; as a user it prints what the refresh did and the skill version.
func TestSkillRefreshRefusesRootAndReports(t *testing.T) {
	var out bytes.Buffer
	ran := false
	m := Machine{Out: &out, Euid: func() int { return 0 }, Refresh: func() ([]string, []string) { ran = true; return nil, nil }}
	if err := m.Skill([]string{"--refresh"}); err == nil || ran || !strings.Contains(err.Error(), "as yourself") {
		t.Fatalf("root: %v ran=%v", err, ran)
	}
	m.Euid = func() int { return 1000 }
	m.Refresh = func() ([]string, []string) { return []string{"/h/a"}, []string{"/h/b differs"} }
	want := "refreshed the agent skill at /h/a\nthe agent skill /h/b differs" + ReplaceHint + "\nSkill version " + schema.AgentSkillVersion() + "\n"
	if err := m.Skill([]string{"--refresh"}); err != nil || out.String() != want {
		t.Fatalf("%v %q", err, out.String())
	}
}

// The catalog's parser does not know the words of `mcp skill`, so archtest cannot try these steps: the verb's own reader does.
func TestTheStepsOfTheSkillAreCallsItTakes(t *testing.T) {
	t.Parallel()
	for name, step := range map[string]nextstep.Step{"get it": getSkill(), "refresh": skillStep("--refresh"), "a folder": skillStep("--install", "--dir", "/a b")} {
		said := step.Said("d1")
		for _, line := range append([]string{said.Next}, said.Or...) {
			words, ok := strings.CutPrefix(strings.ReplaceAll(line, "'/a b'", "/a_b"), "frostline mcp skill ")
			if _, _, _, _, err := skillArguments(strings.Fields(words)); !ok || err != nil {
				t.Errorf("%s: %q: %v", name, line, err)
			}
		}
	}
}
