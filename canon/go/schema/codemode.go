package schema

// CodeModeContract returns verbs.json's code_mode section: the device surface, its types, routes and check files.
func CodeModeContract() []byte { return []byte(codeModeJSON) }

// CodeModeReducers returns fl.js, the reducers the worker prelude installs as fl.
func CodeModeReducers() string { return codeModeReducers }

// CodeModePrelude returns prelude.js, the template of the JavaScript the worker runs before a script.
func CodeModePrelude() string { return codeModePrelude }

// AgentSkill returns docs/agent/SKILL.md, the agent skill of this build.
func AgentSkill() string { return agentSkill }

// RemovedNames returns removed_verbs.json: every old verb, path, flag and Code Mode name, each with the path that does its job now
// and how the caller's own command is rewritten (cli/refusal answers them).
func RemovedNames() []byte { return []byte(removedJSON) }

// RemovedVerbKeys returns the verb keys of removed_verbs.json, one per line (no parsing of the table): a word of a key, an
// old verb path (`snapshot save`), a placeholder (`doctor RUN`) or a flag of a verb (`tap --hold`).
func RemovedVerbKeys() string { return removedVerbKeys }
