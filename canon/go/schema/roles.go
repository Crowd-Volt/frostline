package schema

import "strings"

// VerbRole is what a verb's manifest declares about its place in the core's machinery and the shared-box rules. The authz name
// lists are functions of it (service/authz), and so are the Python CLI's: one declaration in verbs/<verb>.json, no list of names.
type VerbRole struct {
	// CoreRole is "step" (a step the core runs itself for one of its verbs: no caller may name it, whoever they are), "store"
	// (the core's own session and owner stores, which get a lane of their own) or "" (a verb a person or an agent may call).
	CoreRole string
	// DeviceGate is "owner" (the call is judged against the device's owner) or "exempt" (it names no device's session).
	DeviceGate string
	// SharedBox is "member" (a member may call it) or "runtime/admin" (on a shared box only an admin, or the core, may).
	SharedBox string
}

// RoleOf is the declared role of a top-level verb, by its canonical name (aliases already resolved).
func RoleOf(verb string) (VerbRole, bool) {
	role, ok := verbRoles[verb]
	return role, ok
}

// CoreStep reports a step of the core's own verbs (`_runtime`, `_host-step`, ...): the service answers it as an unknown command.
func CoreStep(verb string) bool { return verbRoles[verb].CoreRole == "step" }

// StoreVerb reports the core's own session and owner stores.
func StoreVerb(verb string) bool { return verbRoles[verb].CoreRole == "store" }

// MemberHidden reports an underscore verb a member may type (their client's own helpers: _shot, _scrub, _evidence, ...): the
// shared-box rule hides every other underscore verb from members.
func MemberHidden(verb string) bool {
	role, ok := verbRoles[verb]
	return ok && strings.HasPrefix(verb, "_") && role.SharedBox == "member"
}

// RuntimeCommand reports a verb without an underscore that is still the runtime's own (prewarm, ls-prep): on a shared box only
// an admin runs it directly.
func RuntimeCommand(verb string) bool {
	role, ok := verbRoles[verb]
	return ok && !strings.HasPrefix(verb, "_") && role.SharedBox == "runtime/admin"
}

// DeviceExempt reports a verb the device owner check never applies to: it names no device's session, or reads only the
// caller's own.
func DeviceExempt(verb string) bool { return verbRoles[verb].DeviceGate == "exempt" }

// Roles is every top-level verb's declared role, by canonical name (a copy).
func Roles() map[string]VerbRole {
	out := make(map[string]VerbRole, len(verbRoles))
	for name, role := range verbRoles {
		out[name] = role
	}
	return out
}
