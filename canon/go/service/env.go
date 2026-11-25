package service

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"regexp"
	"sort"
	"strings"

	"frostline/api/wire"
)

// EnvKeep is the caller-environment allowlist (canon/stack/tools/verbs/env_keep.json, today's sudoers env_keep): exact
// names and NAME_* families. A call that carries any other name is refused.
type EnvKeep struct {
	exact    map[string]bool
	prefixes []string
}

// never may not be on the allowlist, whatever the file says: they name the caller, gate the runtime's own commands, or
// choose what the service user runs, reads or writes (tests/test_sudo_env_keep.py NEVER, plus the adapter's own markers).
// never names the variables no allowlist may let cross.
func never() []string {
	return []string{"SUDO_USER", "SUDO_UID", "SUDO_GID", "SUDO_COMMAND", "FROSTLINE_GATED", "FROSTLINE_CORE_IO_DIR",
		"FROSTLINE_HOME", "FROSTLINE_STATE", "FROSTLINE_CACHE", "FROSTLINE_FFMPEG", "FROSTLINE_OCR_HOME", "FROSTLINE_JOURNAL",
		"FROSTLINE_JOURNAL_VIA", "FROSTLINE_SERVICE_USER", "FROSTLINE_MAX_DEVICES", "FROSTLINE_MIN_FREE_GB", "FROSTLINE_CPUS",
		"FROSTLINE_APP_CPUS", "FROSTLINE_SYSTEM_LINK_ROOT", "PATH", "HOME", "USER", "LOGNAME", "LD_PRELOAD", "LD_LIBRARY_PATH",
		"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "XDG_RUNTIME_DIR", "LISTEN_FDS", "LISTEN_PID", "NOTIFY_SOCKET"}
}

func keepName(n string) bool {
	body := strings.TrimSuffix(n, "_*")
	if body == "" || body[0] < 'A' || body[0] > 'Z' {
		return false
	}
	for _, c := range body {
		if (c < 'A' || c > 'Z') && (c < '0' || c > '9') && c != '_' {
			return false
		}
	}
	return true
}

// LoadEnvKeep reads the allowlist: a JSON array of names, each NAME or a NAME_* family.
func LoadEnvKeep(path string) (EnvKeep, error) {
	b, err := os.ReadFile(path) //nolint:gosec // the kit's own file, named by the service's configuration
	if err != nil {
		return EnvKeep{}, fmt.Errorf("env allowlist: %w", err)
	}
	return ParseEnvKeep(b)
}

// EnvKeepFromSchema is the allowlist compiled into the schema catalog (verbs/env_keep.json).
func EnvKeepFromSchema(names []string) (EnvKeep, error) {
	b, err := json.Marshal(names)
	if err != nil {
		return EnvKeep{}, fmt.Errorf("env allowlist: %w", err)
	}
	return ParseEnvKeep(b)
}

// ParseEnvKeep parses the allowlist and refuses one that names a variable that may never cross.
func ParseEnvKeep(b []byte) (EnvKeep, error) {
	if err := wire.Validate(b); err != nil {
		return EnvKeep{}, fmt.Errorf("env allowlist: %w", err)
	}
	var names []string
	if err := json.Unmarshal(b, &names); err != nil {
		return EnvKeep{}, fmt.Errorf("env allowlist: %w", err)
	}
	k := EnvKeep{exact: map[string]bool{}}
	for _, n := range names {
		if !keepName(n) {
			return EnvKeep{}, fmt.Errorf("env allowlist: %q is not NAME or NAME_*", n)
		}
		if p, fam := strings.CutSuffix(n, "*"); fam {
			k.prefixes = append(k.prefixes, p)
		} else {
			k.exact[n] = true
		}
	}
	for _, n := range never() {
		if k.Allowed(n) {
			return EnvKeep{}, fmt.Errorf("env allowlist: %s may never cross to the service", n)
		}
	}
	return k, nil
}

// Allowed reports whether the variable may cross.
func (k EnvKeep) Allowed(name string) bool {
	if k.exact[name] {
		return true
	}
	for _, p := range k.prefixes {
		if strings.HasPrefix(name, p) {
			return true
		}
	}
	return false
}

// ErrEnv is the refusal of a call that carries a variable outside the allowlist.
var ErrEnv = errors.New("environment variable not allowed")

// Check refuses the first name outside the allowlist, in sorted order.
func (k EnvKeep) Check(env map[string]string) error {
	names := make([]string, 0, len(env))
	for n := range env {
		names = append(names, n)
	}
	sort.Strings(names)
	for _, n := range names {
		if !k.Allowed(n) {
			return fmt.Errorf("%w: %s is not passed to Frostline (canon/stack/tools/verbs/env_keep.json)", ErrEnv, n)
		}
		if localeVariables[n] && !localeName.MatchString(env[n]) {
			return fmt.Errorf("%w: %s must be a plain locale name", ErrEnv, n)
		}
	}
	return nil
}

// localeVariables are read only to choose status marks, and only as a plain locale name: a direct socket client may
// send anything, so the core checks the value as the front does.
var localeVariables = map[string]bool{"LANG": true, "LC_ALL": true, "LC_CTYPE": true} //nolint:gochecknoglobals // a constant set

// localeName is C, POSIX, en_US.UTF-8, de_DE@euro: an alphanumeric first character, at most 64 characters.
var localeName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.@+-]{0,63}$`) //nolint:gochecknoglobals // a compiled constant

// childEnvPrefixes and childEnvSwitch: frostline_core._member_child_env (lab 4 L4-0240, review #3 R4), extended to
// FROSTLINE_UITARGET_* (design review F6.4). On a shared box a member's values for these must be short switches, not
// paths: a path there pointed shipped Frostline code at another member's folder.
func childEnvPrefixes() []string {
	return []string{"FROSTLINE_CHILD_ENV_", "FROSTLINE_UITEST_", "FROSTLINE_UITARGET_"}
}

func childEnvSwitch(v string) bool {
	if len(v) > 64 {
		return false
	}
	for _, c := range v {
		ok := c >= 'A' && c <= 'Z' || c >= 'a' && c <= 'z' || c >= '0' && c <= '9' || strings.ContainsRune("_.,:=+-", c)
		if !ok {
			return false
		}
	}
	return true
}

// DropMemberChildEnv removes a member's child-env values that are not short switches, and returns the note the CLI prints
// for them ("" when none were dropped). Admins, root and the service user, and single-user boxes keep every value.
func DropMemberChildEnv(env map[string]string) string {
	var dropped []string
	for k, v := range env {
		for _, p := range childEnvPrefixes() {
			if strings.HasPrefix(k, p) && !childEnvSwitch(v) {
				dropped = append(dropped, k)
				delete(env, k)
				break
			}
		}
	}
	if len(dropped) == 0 {
		return ""
	}
	sort.Strings(dropped)
	return "frostline: on a shared box these variables take short switch values only (no paths); dropped: " +
		strings.Join(dropped, ", ") + "\n"
}
