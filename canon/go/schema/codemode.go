package schema

// CodeModeContract returns verbs.json's code_mode section: the device surface, its types, routes and check files.
func CodeModeContract() []byte { return []byte(codeModeJSON) }

// CodeModeReducers returns fl.js, the reducers the worker prelude installs as fl.
func CodeModeReducers() string { return codeModeReducers }

// CodeModePrelude returns prelude.js, the template of the JavaScript the worker runs before a script.
func CodeModePrelude() string { return codeModePrelude }

// AgentSkill returns docs/agent/SKILL.md, the agent skill of this build.
func AgentSkill() string { return agentSkill }
