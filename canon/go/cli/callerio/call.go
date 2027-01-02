package callerio

import (
	"context"
	"encoding/json"
	"os"
	"strings"

	"frostline/schema"
)

type environKey struct{}

// WithEnviron hands a call made in this process for another caller (a Code Mode run's inner call in `frostline mcp`) that
// caller's environment, which the call carries instead of this process's.
func WithEnviron(ctx context.Context, environ []string) context.Context {
	return context.WithValue(ctx, environKey{}, environ)
}

// environ is the environment ctx was handed (WithEnviron), else this process's.
func environ(ctx context.Context) []string {
	if handed, ok := ctx.Value(environKey{}).([]string); ok {
		return handed
	}
	return os.Environ()
}

// KeptEnv is the part of the call's environment a call carries, the variables the catalog keeps.
func KeptEnv(ctx context.Context, keep []string) map[string]string {
	env := make(map[string]string)
	for _, entry := range environ(ctx) {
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

// PinnedEnv marks every inner call a helper makes for a device-pinned token's session: a Code Mode run or a flow check of that
// session drops FROSTLINE_MCP_RUN_AUTH before its inner calls start and sets this instead. The Python caller's copy
// (frostline_client_main.PINNED_ENV) must name the same variable. It only takes authority away, so any caller may set it.
const PinnedEnv = "FROSTLINE_PINNED"

// PinnedAuthority reports a call made under the MCP session of a device-pinned token: the authority serve gives the session's
// tool calls (FROSTLINE_MCP_RUN_AUTH, cli/serve.MCPAuthority) names the devices the token is pinned to, or cannot be read (fail
// closed), or the call is an inner call of such a session's run (PinnedEnv). The core then reaches only the call device's
// snapshots (wire.Call.Pinned); a call through serve's transport is marked from its token there instead.
func PinnedAuthority(lookup func(string) (string, bool)) bool {
	if _, marked := lookup(PinnedEnv); marked {
		return true
	}
	authority, given := lookup("FROSTLINE_MCP_RUN_AUTH")
	if !given || authority == "" {
		return false
	}
	var held struct {
		Devices []string `json:"devices"`
	}
	return json.Unmarshal([]byte(authority), &held) != nil || len(held.Devices) > 0
}

// RequireRunCustody reports a call a script or an agent makes: it reads only runs its caller owns.
func RequireRunCustody(lookup func(string) (string, bool)) bool {
	_, codeMode := lookup("FROSTLINE_RUN_ID")
	_, mcpAuth := lookup("FROSTLINE_MCP_RUN_AUTH")
	_, mcpChild := lookup("FROSTLINE_MCP_CHILD")
	return codeMode || mcpAuth || mcpChild
}
