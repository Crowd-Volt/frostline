package mcpinstall

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"

	"frostline/schema"
)

// skillName is where an agent reads the skill, under its config folder.
var skillName = filepath.Join("skills", serverName, "SKILL.md") //nolint:gochecknoglobals // a fixed path

// skillRecord names the file, in the folder of the contexts, that holds what frostline last wrote at each skill copy (path ->
// sha256 of the text): a copy that no longer has it was edited by its owner since, and is left as it is.
const skillRecord = "skill-copies.json"

// RefreshSkills brings each copy of the agent skill already on this machine to the text of this build, which carries it
// (BUG-skill-copies-never-refresh: the copies stayed at the build that wrote them, and agents followed verbs since moved). It
// runs as `frostline mcp` starts, as the agent's user, so a client `update`, its rollback or a kit upgrade reaches the copies
// at the next agent session: a copy has the text of the build that serves the agent. The copies are Claude Code's and Codex's
// skills/frostline/SKILL.md under their config folders. It only refreshes:
//   - a folder without the skill gets none, and a file that is not this skill (its front matter) stays;
//   - a copy whose text is not the one frostline last wrote there (record, in the folder of the contexts) was edited by its
//     owner and stays; a copy from before the record (no entry) is frostline's;
//   - a copy that cannot be replaced safely (a link out of its folder, a read-only or hard-linked file) stays, and is named.
//
// -> the paths rewritten, and why a copy with other text was left.
func RefreshSkills(getenv func(string) string, recordDir string) (updated, left []string) {
	all, err := agents(getenv)
	if err != nil {
		return nil, nil
	}
	text, sum := []byte(schema.AgentSkill()), textSum([]byte(schema.AgentSkill()))
	record, wrote := readSkillRecord(recordDir), map[string]string{}
	seen := map[string]bool{}
	for _, a := range all {
		to := file{folder: a.config.folder, name: skillName}
		if a.skill != nil {
			to = *a.skill
		} else if a.name != "codex" {
			continue
		}
		path := to.path()
		if seen[path] {
			continue
		}
		seen[path] = true
		old, err := to.read()
		if err != nil || !old.exists || !isAgentSkill(old.data) {
			continue // a copy that cannot be read is often a link to another one, which is refreshed by its own name
		}
		if bytes.Equal(old.data, text) {
			if record[path] != sum { // frostline's text, whoever put it there (mcp skill --install): an edit from now on shows
				wrote[path] = sum
			}
			continue
		}
		if want, ok := record[path]; ok && want != textSum(old.data) {
			left = append(left, path+" differs from what frostline wrote there, so it is kept as edited")
			continue
		}
		if err := old.editable(); err != nil {
			left = append(left, path+" "+err.Error())
			continue
		}
		if err := apply([]write{{to: to, old: old, data: text}}); err != nil {
			left = append(left, path+": "+err.Error())
			continue
		}
		wrote[path] = sum
		updated = append(updated, path)
	}
	noteSkillsWritten(recordDir, wrote)
	return updated, left
}

// noteSkillWritten records that frostline wrote text at path (mcp install).
func noteSkillWritten(recordDir, path string, text []byte) {
	noteSkillsWritten(recordDir, map[string]string{path: textSum(text)})
}

// noteSkillsWritten puts these entries in the record as it is now: an `frostline mcp` that started beside this one keeps its own.
func noteSkillsWritten(recordDir string, wrote map[string]string) {
	if len(wrote) == 0 {
		return
	}
	record := readSkillRecord(recordDir)
	for path, sum := range wrote {
		record[path] = sum
	}
	writeSkillRecord(recordDir, record)
}

func textSum(text []byte) string {
	sum := sha256.Sum256(text)
	return hex.EncodeToString(sum[:])
}

// readSkillRecord is the record; one that cannot be read is empty, so every copy counts as frostline's (as before it). It is
// read as the agent configs are (confine.go): no link out of the folder, no FIFO or device, a bounded size.
func readSkillRecord(dir string) map[string]string {
	record := map[string]string{}
	if dir == "" {
		return record
	}
	if c, err := (file{folder: dir, name: skillRecord}).read(); err == nil && c.exists {
		_ = json.Unmarshal(c.data, &record)
	}
	if record == nil {
		record = map[string]string{}
	}
	return record
}

// writeSkillRecord replaces the record as the agent configs are written (staged, then one rename; mode 0600). A record that
// cannot be written costs only the edit check of a later run.
func writeSkillRecord(dir string, record map[string]string) {
	if dir == "" || os.MkdirAll(dir, 0o700) != nil {
		return
	}
	data, err := json.MarshalIndent(record, "", " ")
	if err != nil {
		return
	}
	to := file{folder: dir, name: skillRecord}
	if old, err := to.read(); err == nil {
		_ = apply([]write{{to: to, old: old, data: append(data, '\n')}})
	}
}

// RefreshAtStart is RefreshSkills as `frostline mcp` starts (on the box, or through a context on a laptop), with what it did on
// stderr: stdout is the agent's protocol. Not as root, who has no agent's copies. The record sits beside the contexts.
func RefreshAtStart(getenv func(string) string, configDir func() (string, error), uid func() int, stderr io.Writer) {
	if uid != nil && uid() == 0 {
		return
	}
	dir, err := configDir()
	if err != nil {
		dir = ""
	}
	updated, left := RefreshSkills(getenv, dir)
	for _, path := range updated {
		_, _ = fmt.Fprintf(stderr, "frostline: the agent skill at %s now has this build's text\n", path)
	}
	for _, why := range left {
		_, _ = fmt.Fprintf(stderr, "frostline: the agent skill %s; replace it with: frostline mcp skill --print\n", why)
	}
}

// isAgentSkill is true for a file that is this skill in some build: its front matter names it.
func isAgentSkill(data []byte) bool {
	head, _, found := bytes.Cut(bytes.TrimPrefix(data, []byte("---\n")), []byte("\n---\n"))
	if !found || !bytes.HasPrefix(data, []byte("---\n")) {
		return false
	}
	for _, line := range bytes.Split(head, []byte("\n")) {
		if string(bytes.TrimSpace(line)) == "name: "+serverName {
			return true
		}
	}
	return false
}
