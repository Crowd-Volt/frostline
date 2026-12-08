package frontdocs

import (
	"bytes"
	"strings"
	"testing"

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
