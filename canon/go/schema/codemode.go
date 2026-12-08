package schema

import (
	"crypto/sha256"
	"encoding/hex"
	"strings"
)

// CodeModeContract returns verbs.json's code_mode section: the device surface, its types, routes and check files.
func CodeModeContract() []byte { return []byte(codeModeJSON) }

// CodeModeReducers returns fl.js, the reducers the worker prelude installs as fl.
func CodeModeReducers() string { return codeModeReducers }

// CodeModePrelude returns prelude.js, the template of the JavaScript the worker runs before a script.
func CodeModePrelude() string { return codeModePrelude }

// AgentSkill returns docs/agent/SKILL.md, the agent skill of this build.
func AgentSkill() string { return agentSkill }

// AgentSkillURI is where the MCP server serves the skill: a resource in the skill:// scheme of the MCP skills extension.
const AgentSkillURI = "skill://frostline/SKILL.md"

// AgentSkillVersion names this build's skill text: the first 12 hex digits of the SHA-256 of docs/agent/SKILL.md. Two builds
// with the same text have the same version, so a copy is stale only when the words changed.
func AgentSkillVersion() string { return skillVersion(agentSkill) }

// AgentSkillText is the skill as it is installed and served: docs/agent/SKILL.md and a last line naming its version, so an
// agent holding a copy can tell it from the one the MCP server's instructions name.
func AgentSkillText() string { return StampSkill(agentSkill) }

// isStamped reports a text exactly as some build stamped it: its last line names the version of everything above it.
func isStamped(text string) bool {
	i := strings.LastIndex(text, skillStamp)
	return i >= 0 && StampSkill(text[:i]) == text
}

// skillStamp starts the stamped text's last line.
const skillStamp = "\nSkill version `"

func skillVersion(body string) string {
	sum := sha256.Sum256([]byte(body))
	return hex.EncodeToString(sum[:])[:12]
}

// StampSkill is body with the last line that names its version (AgentSkillText of a build whose SKILL.md is body).
func StampSkill(body string) string {
	return body + skillStamp + skillVersion(body) + "`. If the frostline MCP server's instructions name another " +
		"version, this copy is stale: read MCP resource `" + AgentSkillURI + "` for the current text, and run " +
		"`frostline mcp skill --refresh` to update the files.\n"
}

// RemovedNames returns removed_verbs.json: every old verb, path, flag and Code Mode name, each with the path that does its job now
// and how the caller's own command is rewritten (cli/refusal answers them).
func RemovedNames() []byte { return []byte(removedJSON) }

// RemovedVerbKeys returns the verb keys of removed_verbs.json, one per line (no parsing of the table): a word of a key, an
// old verb path (`snapshot save`), a placeholder (`doctor RUN`) or a flag of a verb (`tap --hold`).
func RemovedVerbKeys() string { return removedVerbKeys }
