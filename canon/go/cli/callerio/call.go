package callerio

import (
	"encoding/json"
	"os"
	"strings"

	"frostline/schema"
)

// KeptEnvironment is the part of this process's environment a call carries: the variables the catalog keeps.
func KeptEnvironment(keep []string) map[string]string {
	env := make(map[string]string)
	for _, entry := range os.Environ() {
		name, value, _ := strings.Cut(entry, "=")
		if schema.EnvKept(keep, name, value) {
			env[name] = value
		}
	}
	return env
}

// StreamsInput reports whether the verb reads the caller's stdin for these arguments.
func StreamsInput(catalog *schema.Catalog, verb string, args json.RawMessage) bool {
	var manifest struct {
		Guard struct {
			StdinWhen schema.StdinWhen `json:"stdin_when"`
			Stdin     bool
		}
	}
	return json.Unmarshal(catalog.Verbs[verb].Manifest, &manifest) == nil && (manifest.Guard.Stdin || manifest.Guard.StdinWhen.Matches(args))
}

// RequireRunCustody reports a call a script or an agent makes: it reads only runs its caller owns.
func RequireRunCustody(lookup func(string) (string, bool)) bool {
	_, codeMode := lookup("FROSTLINE_RUN_ID")
	_, mcpAuth := lookup("FROSTLINE_MCP_RUN_AUTH")
	_, mcpChild := lookup("FROSTLINE_MCP_CHILD")
	return codeMode || mcpAuth || mcpChild
}

// ActingFor is the account a call from this front is made for. The service-side CLI (the service account, run by sudo or by
// the core for a caller's verb) calls the core through the front on that caller's behalf, and what it was started for is in
// SUDO_USER, which sudo or the core wrote and no caller can set. The call names it, so the core decides it under that
// account's rules and never as the service itself (wire Call.ActingFor). A front run by anyone else names nobody (its peer
// credential is its identity), and so does a call from the service account whose environment has no SUDO_USER: the kit's own
// job, which starts with SUDO_USER removed.
func ActingFor(service bool, getenv func(string) string) string {
	if !service {
		return ""
	}
	return getenv("SUDO_USER")
}
