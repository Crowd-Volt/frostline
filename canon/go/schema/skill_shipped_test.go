package schema

import (
	"crypto/sha256"
	"encoding/hex"
	"strings"
	"testing"
)

// A text is a build's only when it is exactly one: this build's or another's stamped text, or an unstamped text a build
// shipped before the stamp. An edit anywhere, at the stamp line included, makes it the owner's.
func TestIsBuildSkillIsExactlyWhatABuildInstalled(t *testing.T) {
	older := "---\nname: frostline\ndescription: an older build's\n---\n"
	sum := sha256.Sum256([]byte(older))
	shippedSkills[hex.EncodeToString(sum[:])] = true
	defer delete(shippedSkills, hex.EncodeToString(sum[:]))
	for text, want := range map[string]bool{
		AgentSkillText():                true,
		StampSkill(older):               true,
		older:                           true,
		older + "My note.\n":            false,
		AgentSkillText() + "My note.\n": false,
		strings.TrimSuffix(AgentSkillText(), "\n"):                                false,
		strings.Replace(StampSkill(older), "older", "edited", 1):                  false,
		strings.Replace(AgentSkillText(), AgentSkillVersion(), "0123456789ab", 1): false,
		"---\nname: frostline\n---\n":                                             false,
	} {
		if IsBuildSkill(text) != want {
			t.Errorf("%.40q...%q: want %v", text, text[max(0, len(text)-30):], want)
		}
	}
	if len(shippedSkills) != 55 {
		t.Fatalf("the shipped list is fixed at 54 texts: %d", len(shippedSkills)-1)
	}
}
