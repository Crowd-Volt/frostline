package render

// ClientErrorKind identifies a failure produced before dispatch or while publishing output.
type ClientErrorKind string

// The caller-side error kinds in the public JSON envelope.
const (
	ClientUsage       ClientErrorKind = "usage"
	ClientPermission  ClientErrorKind = "permission"
	ClientRemoved     ClientErrorKind = "removed"
	ClientPublication ClientErrorKind = "publication"
	ClientUnreachable ClientErrorKind = "unreachable"
)
