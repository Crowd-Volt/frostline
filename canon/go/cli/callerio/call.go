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
