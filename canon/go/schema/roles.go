package schema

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
	// ReadsOpen, ReadsDevice and ReadsResolved are the read sets (authz.reads): a verb that reads no one device's session, one that
	// reads the device it names, one whose device is resolved by the core. A verb in none of them is not a read: it fails closed.
	ReadsOpen, ReadsDevice, ReadsResolved bool
	// Diagnostic verbs say what the box is doing (`doctor`, `device list`, `_ps`) and get call slots of their own.
	Diagnostic bool
	// CarriesPrevious verbs reply with what the last input did; StopsSettle verbs end a device's settle watch.
	CarriesPrevious, StopsSettle bool
}

// RoleOf is the declared role of a top-level verb, by its canonical name (aliases already resolved).
func RoleOf(verb string) (VerbRole, bool) {
	role, ok := verbRoles[verb]
	return role, ok
}

// CoreStep reports a step of the core's own verbs (`_runtime`, `_test-step`, ...): the service answers it as an unknown command.
func CoreStep(verb string) bool { return verbRoles[verb].CoreRole == "step" }

// StoreVerb reports the core's own session and owner stores.
func StoreVerb(verb string) bool { return verbRoles[verb].CoreRole == "store" }

// Declared is the declared role of a verb by name: the zero role (no read set, nothing declared) for a name the catalog does not know,
// so a missing entry fails closed.
func Declared(verb string) VerbRole { return verbRoles[verb] }

// Roles is every top-level verb's declared role, by canonical name (a copy).
func Roles() map[string]VerbRole {
	out := make(map[string]VerbRole, len(verbRoles))
	for name, role := range verbRoles {
		out[name] = role
	}
	return out
}

// IsOperationWord reports the first word of an operation (`state` for `state push`): a word the front answers as its own.
func IsOperationWord(word string) bool { return operationWords[word] }
