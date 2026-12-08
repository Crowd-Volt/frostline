package mcpinstall

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/schema"
)

// BUG-skill-copies-never-refresh: a box's copies were written on 11-29 and on 12-07 still told agents `frostline add`,
// through several client updates.
func TestRefreshSkillsBringsOnlyTheInstalledCopiesToThisBuild(t *testing.T) {
	home := t.TempDir()
	claude, codex, cursor := filepath.Join(home, ".claude"), filepath.Join(home, "codex-home"), filepath.Join(home, ".cursor")
	getenv := func(k string) string {
		return map[string]string{"HOME": home, "CODEX_HOME": codex}[k]
	}
	old := schema.StampSkill("---\nname: frostline\ndescription: an older build's\n---\n\nRun `frostline add APP`.\n")
	write := func(path, text string, mode os.FileMode) {
		t.Helper()
		if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
			t.Fatal(err)
		}
		_ = os.Chmod(path, 0o600) // a read-only copy from before is written again
		if err := os.WriteFile(path, []byte(text), mode); err != nil {
			t.Fatal(err)
		}
		if err := os.Chmod(path, mode); err != nil {
			t.Fatal(err)
		}
	}
	claudeSkill, codexSkill := filepath.Join(claude, skillName), filepath.Join(codex, skillName)
	write(claudeSkill, old, 0o644)
	write(codexSkill, old, 0o640)
	write(filepath.Join(cursor, "mcp.json"), "{}", 0o644) // Cursor reads no skill: none is added there
	updated, left := RefreshSkills(getenv)
	if !slices.Equal(updated, []string{claudeSkill, codexSkill}) || len(left) != 0 {
		t.Fatalf("updated %v left %v", updated, left)
	}
	for _, p := range []string{claudeSkill, codexSkill} {
		if got, err := os.ReadFile(p); err != nil || string(got) != schema.AgentSkillText() { //nolint:gosec // the test's own folder
			t.Fatalf("%s: %v %.60q", p, err, got)
		}
	}
	if info, err := os.Stat(codexSkill); err != nil || info.Mode().Perm() != 0o640 {
		t.Fatalf("the copy keeps its mode: %v %v", info, err)
	}
	if _, err := os.Stat(filepath.Join(cursor, skillName)); !os.IsNotExist(err) {
		t.Fatalf("no skill is added: %v", err)
	}
	if updated, left = RefreshSkills(getenv); len(updated)+len(left) != 0 {
		t.Fatalf("a current copy is left as it is: %v %v", updated, left)
	}

	// only refresh: no copy, no new one; a file there that is not this skill stays; a read-only copy is named, not changed
	if err := os.RemoveAll(filepath.Join(claude, "skills")); err != nil {
		t.Fatal(err)
	}
	write(codexSkill, "---\nname: someone-elses\n---\nmine\n", 0o644)
	if updated, left = RefreshSkills(getenv); len(updated)+len(left) != 0 {
		t.Fatalf("updated %v left %v", updated, left)
	}
	if _, err := os.Stat(claudeSkill); !os.IsNotExist(err) {
		t.Fatalf("a removed copy is not added back: %v", err)
	}
	write(codexSkill, old, 0o444)
	if updated, left = RefreshSkills(getenv); len(updated) != 0 || len(left) != 1 || !strings.Contains(left[0], "read-only") {
		t.Fatalf("updated %v left %v", updated, left)
	}
	if got, _ := os.ReadFile(codexSkill); string(got) != old { //nolint:gosec // the test's own folder
		t.Fatalf("a read-only copy stays: %.60q", got)
	}
}

func TestIsAgentSkillReadsTheFrontMatter(t *testing.T) {
	for text, want := range map[string]bool{
		schema.AgentSkillText():                       true,
		"---\nname: frostline\n---\n":                 true,
		"---\ndescription: x\nname: frostline\n---\n": true,
		"---\nname: frostline-extra\n---\n":           false,
		"name: frostline\n":                           false,
		"---\nname: frostline\n":                      false,
		"# notes\n---\nname: frostline\n---\n":        false,
	} {
		if isAgentSkill([]byte(text)) != want {
			t.Errorf("%q: want %v", text, want)
		}
	}
}

// Beside the folders mcp install writes, a refresh reaches the copies in ~/.claude and each ~/.claude-NAME (this box's
// CLAUDE_CONFIG_DIR folders), ~/.codex when CODEX_HOME moved Codex, ~/.agents and ~/.cursor; a folder named twice is
// refreshed once, and FROSTLINE_SKILL_REFRESH=0 writes nothing.
func TestRefreshSkillsReachesEveryAgentFolderOnce(t *testing.T) {
	home := t.TempDir()
	env := map[string]string{"HOME": home, "CLAUDE_CONFIG_DIR": filepath.Join(home, ".claude-work"), "CODEX_HOME": filepath.Join(home, "codex")}
	getenv := func(k string) string { return env[k] }
	old := schema.StampSkill("---\nname: frostline\ndescription: an older build's\n---\n") // as that build wrote it
	var want []string
	for _, folder := range []string{".claude-work", ".claude-personal", "codex", ".claude", ".codex", ".agents", ".cursor"} {
		path := filepath.Join(home, folder, skillName)
		if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(old), 0o644); err != nil { //nolint:gosec // not a secret
			t.Fatal(err)
		}
		want = append(want, path)
	}
	if err := os.WriteFile(filepath.Join(home, ".claude-backup"), []byte("not a folder"), 0o600); err != nil {
		t.Fatal(err)
	}
	env[RefreshOff] = "0"
	if updated, left := RefreshSkills(getenv); updated != nil || left != nil {
		t.Fatalf("off: %v %v", updated, left)
	}
	delete(env, RefreshOff)
	updated, left := RefreshSkills(getenv)
	slices.Sort(updated)
	slices.Sort(want)
	if !slices.Equal(updated, want) || len(left) != 0 {
		t.Fatalf("updated %v left %v", updated, left)
	}
}

// A copy is rewritten only when it is exactly a text some build installed: an edit, a text frostline
// never wrote, or this build's text with a note added stays, under whatever name reaches it; one file under two names (a
// linked folder) is one copy.
func TestRefreshSkillsKeepsEveryEditedCopy(t *testing.T) {
	older := schema.StampSkill("---\nname: frostline\ndescription: an older build's\n---\n")
	put := func(t *testing.T, path, text string) {
		t.Helper()
		if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(text), 0o644); err != nil { //nolint:gosec // not a secret
			t.Fatal(err)
		}
	}
	for name, link := range map[string][2]string{"config folder linked": {".claude", ".claude-personal"}, "agents linked": {".agents", ".claude"}} {
		home := t.TempDir()
		env := map[string]string{"HOME": home}
		if link[1] == ".claude-personal" {
			env["CLAUDE_CONFIG_DIR"] = filepath.Join(home, ".claude-personal")
		}
		getenv := func(k string) string { return env[k] }
		copied := filepath.Join(home, link[1], skillName)
		put(t, copied, older)
		if err := os.Symlink(link[1], filepath.Join(home, link[0])); err != nil {
			t.Fatal(err)
		}
		if updated, left := RefreshSkills(getenv); len(updated) != 1 || len(left) != 0 {
			t.Fatalf("%s: one file is one copy: %v %v", name, updated, left)
		}
		edited := schema.AgentSkillText() + "My own note.\n"
		put(t, copied, edited)
		updated, left := RefreshSkills(getenv)
		if got, _ := os.ReadFile(copied); string(got) != edited || len(updated) != 0 || len(left) != 1 { //nolint:gosec // the test's own file
			t.Fatalf("%s: the edit was lost: %v %v", name, updated, left)
		}
	}
	home := t.TempDir()
	getenv := func(k string) string { return map[string]string{"HOME": home}[k] }
	keep := map[string]string{
		filepath.Join(home, ".claude", skillName):      "---\nname: frostline\ndescription: written by hand\n---\n", // never frostline's
		filepath.Join(home, ".agents", skillName):      schema.AgentSkillText() + "My own note.\n",                  // --install --dir, then edited
		filepath.Join(home, ".claude-work", skillName): strings.Replace(older, "older", "edited", 1),                // stamped, then edited
		filepath.Join(home, ".cursor", skillName):      strings.TrimSuffix(older, "\n"),                             // even at the stamp line
	}
	for path, text := range keep {
		put(t, path, text)
	}
	put(t, filepath.Join(home, ".codex", skillName), older)
	updated, left := RefreshSkills(getenv)
	if !slices.Equal(updated, []string{filepath.Join(home, ".codex", skillName)}) || len(left) != len(keep) {
		t.Fatalf("updated %v left %v", updated, left)
	}
	for path, text := range keep {
		if got, _ := os.ReadFile(path); string(got) != text { //nolint:gosec // the test's own file
			t.Fatalf("%s was rewritten", path)
		}
	}
}
