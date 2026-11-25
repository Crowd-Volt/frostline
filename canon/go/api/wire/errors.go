package wire

import "encoding/json"

// Code is the closed set of typed error kinds a reply can carry (design §4). The front maps them to exit codes and text at
// one table in render/; the wire only guarantees the set.
type Code string

// The error codes.
const (
	CodeUsage               Code = "usage"
	CodeDenied              Code = "denied"
	CodeNoSession           Code = "no-session"
	CodeStaleSession        Code = "stale_session"
	CodeBusy                Code = "busy"
	CodeDeadline            Code = "deadline"
	CodeEvidenceUnavailable Code = "evidence_unavailable"
	CodeDeviceFailure       Code = "device_failure"
	CodeOutcomeUnknown      Code = "outcome_unknown"
	CodeServiceRestarting   Code = "service_restarting"
)

// Codes lists every Code; a code not in it is refused on decode.
var Codes = [...]Code{CodeUsage, CodeDenied, CodeNoSession, CodeStaleSession, CodeBusy, CodeDeadline, CodeEvidenceUnavailable,
	CodeDeviceFailure, CodeOutcomeUnknown, CodeServiceRestarting}

// Effect says whether the call's external effect happened: "none" (nothing was sent), "unknown" (it may have been: look up
// the receipt; never replay) or "applied".
type Effect string

// The effect statuses.
const (
	EffectNone    Effect = "none"
	EffectUnknown Effect = "unknown"
	EffectApplied Effect = "applied"
)

// Error is a typed failure carried by an exit frame.
type Error struct {
	Code    Code            `json:"code"`
	Message string          `json:"message"`
	Phase   string          `json:"phase,omitempty"`
	Effect  Effect          `json:"effect,omitempty"`
	Data    json.RawMessage `json:"data,omitempty"`
}

func (e *Error) Error() string { return string(e.Code) + ": " + e.Message }

func (e *Error) check() error {
	known := false
	for _, c := range Codes {
		known = known || c == e.Code
	}
	switch {
	case !known:
		return refuse("unknown error code")
	case len(e.Message) > MaxMessage:
		return refuse("error message too long")
	case e.Phase != "" && !rePhase.MatchString(e.Phase):
		return refuse("invalid error phase")
	case e.Effect != "" && e.Effect != EffectNone && e.Effect != EffectUnknown && e.Effect != EffectApplied:
		return refuse("invalid error effect")
	case e.Data != nil && !isObject(e.Data):
		return refuse("error data must be an object")
	}
	return nil
}
