package mcpinstall

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/schema"
)

// BUG-skill-copies-never-refresh: dev-box's copies were written on 11-29 and on 12-07 still told agents `frostline add`,
// through several client updates.
func TestRefreshSkillsBringsOnlyTheInstalledCopiesToThisBuild(t *testing.T) {
	home := t.TempDir()
	claude, codex, cursor := filepath.Join(home, ".claude"), filepath.Join(home, "codex-home"), filepath.Join(home, ".cursor")
	getenv := func(k string) string {
		return map[string]string{"HOME": home, "CODEX_HOME": codex}[k]
	}
	record := filepath.Join(home, ".config", "frostline")
	old := "---\nname: frostline\ndescription: an older build's\n---\n\nRun `frostline add APP`.\n"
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
	updated, left := RefreshSkills(getenv, record)
	if !slices.Equal(updated, []string{claudeSkill, codexSkill}) || len(left) != 0 {
		t.Fatalf("updated %v left %v", updated, left)
	}
	for _, p := range []string{claudeSkill, codexSkill} {
		if got, err := os.ReadFile(p); err != nil || string(got) != schema.AgentSkill() { //nolint:gosec // the test's own folder
			t.Fatalf("%s: %v %.60q", p, err, got)
		}
	}
	if info, err := os.Stat(codexSkill); err != nil || info.Mode().Perm() != 0o640 {
		t.Fatalf("the copy keeps its mode: %v %v", info, err)
	}
	if _, err := os.Stat(filepath.Join(cursor, skillName)); !os.IsNotExist(err) {
		t.Fatalf("no skill is added: %v", err)
	}
	if updated, left = RefreshSkills(getenv, record); len(updated)+len(left) != 0 {
		t.Fatalf("a current copy is left as it is: %v %v", updated, left)
	}

	// only refresh: no copy, no new one; a file there that is not this skill stays; a read-only copy is named, not changed
	if err := os.RemoveAll(filepath.Join(claude, "skills")); err != nil {
		t.Fatal(err)
	}
	write(codexSkill, "---\nname: someone-elses\n---\nmine\n", 0o644)
	if updated, left = RefreshSkills(getenv, record); len(updated)+len(left) != 0 {
		t.Fatalf("updated %v left %v", updated, left)
	}
	if _, err := os.Stat(claudeSkill); !os.IsNotExist(err) {
		t.Fatalf("a removed copy is not added back: %v", err)
	}
	write(codexSkill, old, 0o444)
	noteSkillWritten(record, codexSkill, []byte(old)) // frostline's own older text, which it may replace
	if updated, left = RefreshSkills(getenv, record); len(updated) != 0 || len(left) != 1 || !strings.Contains(left[0], "read-only") {
		t.Fatalf("updated %v left %v", updated, left)
	}
	if got, _ := os.ReadFile(codexSkill); string(got) != old { //nolint:gosec // the test's own folder
		t.Fatalf("a read-only copy stays: %.60q", got)
	}
}

// REV-2332 1: a copy its owner edited after frostline wrote it is theirs; a copy from before the record is frostline's.
func TestRefreshSkillsKeepsACopyItsOwnerEdited(t *testing.T) {
	home := t.TempDir()
	getenv := func(k string) string { return map[string]string{"HOME": home}[k] }
	record := filepath.Join(home, ".config", "frostline")
	skill := filepath.Join(home, ".claude", skillName)
	if err := os.MkdirAll(filepath.Dir(skill), 0o750); err != nil {
		t.Fatal(err)
	}
	put := func(text string) {
		t.Helper()
		if err := os.WriteFile(skill, []byte(text), 0o644); err != nil { //nolint:gosec // a skill is not a secret
			t.Fatal(err)
		}
	}
	put(schema.AgentSkill()) // a copy of this build's text from before the record: it is noted, not rewritten
	if updated, _ := RefreshSkills(getenv, record); len(updated) != 0 {
		t.Fatalf("updated %v", updated)
	}
	edited := schema.AgentSkill() + "\nMy own note.\n"
	put(edited)
	if updated, left := RefreshSkills(getenv, record); len(updated) != 0 || len(left) != 1 || !strings.Contains(left[0], "kept as edited") {
		t.Fatalf("an edited copy is its owner's, and said: %v %v", updated, left)
	}
	if got, _ := os.ReadFile(skill); string(got) != edited { //nolint:gosec // the test's own folder
		t.Fatalf("%.60q", got)
	}
	// what frostline wrote and nobody changed follows the build that serves the agent (an update, or its rollback)
	if err := os.Remove(filepath.Join(record, skillRecord)); err != nil {
		t.Fatal(err)
	}
	noteSkillWritten(record, skill, []byte(edited)) // as an older build would have recorded its own text
	if updated, _ := RefreshSkills(getenv, record); len(updated) != 1 {
		t.Fatalf("updated %v", updated)
	}
	if got := readSkillRecord(record)[skill]; got != textSum([]byte(schema.AgentSkill())) {
		t.Fatalf("record %q", got)
	}
	if info, err := os.Stat(filepath.Join(record, skillRecord)); err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("record %v %v", info, err)
	}
	// REV-2332 r2: `mcp skill --install` put this build's text over a recorded copy; the entry follows, so the copy is not frozen
	noteSkillWritten(record, skill, []byte("an older build's text"))
	put(schema.AgentSkill())
	RefreshSkills(getenv, record)
	if got := readSkillRecord(record)[skill]; got != textSum([]byte(schema.AgentSkill())) {
		t.Fatalf("record %q", got)
	}
}

// REV-2332 r2: the record is merged at the write (a start beside this one keeps its entries); a FIFO there is read as no record
// without waiting, and a link out of the folder is neither read nor written through.
func TestTheSkillRecordIsMergedAndReadWithoutWaiting(t *testing.T) {
	dir := t.TempDir()
	noteSkillWritten(dir, "/a", []byte("a"))
	noteSkillsWritten(dir, map[string]string{"/b": "b"})
	if got := readSkillRecord(dir); got["/a"] != textSum([]byte("a")) || got["/b"] != "b" {
		t.Fatalf("record %v", got)
	}
	path := filepath.Join(dir, skillRecord)
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(path, 0o600); err != nil {
		t.Fatal(err)
	}
	done := make(chan map[string]string, 1)
	go func() { done <- readSkillRecord(dir) }()
	select {
	case got := <-done:
		if len(got) != 0 {
			t.Fatalf("record %v", got)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("a FIFO at the record's name held the read")
	}
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	outside := filepath.Join(t.TempDir(), "elsewhere.json")
	if err := os.WriteFile(outside, []byte(`{"/a":"x"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, path); err != nil {
		t.Fatal(err)
	}
	noteSkillWritten(dir, "/b", []byte("b"))
	if got := readSkillRecord(dir); len(got) != 0 {
		t.Fatalf("a link out of the folder is not followed: %v", got)
	}
	if got, _ := os.ReadFile(outside); string(got) != `{"/a":"x"}` { //nolint:gosec // the test's own file
		t.Fatalf("nor written through: %s", got)
	}
}

func TestIsAgentSkillReadsTheFrontMatter(t *testing.T) {
	for text, want := range map[string]bool{
		schema.AgentSkill():                           true,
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
