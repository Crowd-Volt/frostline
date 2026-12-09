package serve

import (
	"encoding/json"
	"fmt"
	"io"

	"frostline/schema"
)

// SecretArgWarning is one stderr line for an up call whose app arguments include a --secret-arg, on a box whose team.json
// (teamPath, owned by owner) lists more than one member: the value is in the launched app's Linux command line, and /proc
// on a team box has no hidepid, so every account can read it (MEASURED metal-16 12-08). Empty otherwise; the launch is
// unchanged either way.
func SecretArgWarning(args schema.RawArgs, teamPath string, owner uint32) string {
	raw, err := json.Marshal(args)
	if err != nil {
		return ""
	}
	decoded, err := schema.DecodeArgs("up", raw)
	up, ok := decoded.(*schema.UpArgs)
	if err != nil || !ok || up == nil {
		return ""
	}
	secret := false
	for _, arg := range up.AppArg {
		secret = secret || arg.Secret != nil
	}
	if !secret {
		return ""
	}
	team, err := ReadTeam(teamPath, owner)
	if err != nil || team == nil || len(team.Members) < 2 {
		return ""
	}
	return "warning: --secret-arg values are in the app's command line, which every account on this team box can read; pass secrets with --secret-env instead"
}

// WarnSecretArg prints SecretArgWarning for this box's team.json on w, for a call that launches on this machine (local).
func WarnSecretArg(w io.Writer, args schema.RawArgs, local bool) {
	if line := SecretArgWarning(args, TeamPath, 0); local && line != "" {
		_, _ = fmt.Fprintln(w, line)
	}
}
