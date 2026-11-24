package model

import "fmt"

// ErrorCode is the stable code of a command error. Client edges map it to exit codes and JSON fields at one table.
type ErrorCode uint8

// The error codes.
const (
	CodeUsage ErrorCode = iota + 1
	CodeDenied
	CodeStaleSession
	CodeBusy
	CodeDeadline
	CodeEvidenceUnavailable
	CodeDeviceFailure
	CodeOutcomeUnknown
	// CodeServiceRestarting ends a call that the box service drained (design §2). It is new in Go.
	CodeServiceRestarting
)

func (c ErrorCode) String() string {
	switch c {
	case CodeUsage:
		return "usage"
	case CodeDenied:
		return "denied"
	case CodeStaleSession:
		return "stale-session"
	case CodeBusy:
		return "busy"
	case CodeDeadline:
		return "deadline"
	case CodeEvidenceUnavailable:
		return "evidence-unavailable"
	case CodeDeviceFailure:
		return "device-failure"
	case CodeOutcomeUnknown:
		return "outcome-unknown"
	case CodeServiceRestarting:
		return "service-restarting"
	}
	return fmt.Sprintf("ErrorCode(%d)", uint8(c))
}

// Valid reports whether c is a declared code.
func (c ErrorCode) Valid() bool { return c >= CodeUsage && c <= CodeServiceRestarting }

// ErrorCodes lists every code.
func ErrorCodes() []ErrorCode {
	return []ErrorCode{
		CodeUsage, CodeDenied, CodeStaleSession, CodeBusy, CodeDeadline, CodeEvidenceUnavailable, CodeDeviceFailure,
		CodeOutcomeUnknown, CodeServiceRestarting,
	}
}

// ParseErrorCode is the inverse of ErrorCode.String.
func ParseErrorCode(s string) (ErrorCode, bool) {
	for _, c := range ErrorCodes() {
		if c.String() == s {
			return c, true
		}
	}
	return 0, false
}

// ErrorPhase is where a command stopped.
type ErrorPhase uint8

// The error phases.
const (
	StagePlan ErrorPhase = iota + 1
	StageInject
	StageSettle
)

func (p ErrorPhase) String() string {
	switch p {
	case StagePlan:
		return "plan"
	case StageInject:
		return "inject"
	case StageSettle:
		return "settle"
	}
	return fmt.Sprintf("ErrorPhase(%d)", uint8(p))
}

// Valid reports whether p is a declared phase.
func (p ErrorPhase) Valid() bool { return p >= StagePlan && p <= StageSettle }

// ParseErrorPhase is the inverse of ErrorPhase.String.
func ParseErrorPhase(s string) (ErrorPhase, bool) {
	for _, p := range []ErrorPhase{StagePlan, StageInject, StageSettle} {
		if p.String() == s {
			return p, true
		}
	}
	return 0, false
}

// EffectStatus is what the command did to the device before it stopped.
type EffectStatus uint8

// The effect statuses.
const (
	EffectNone EffectStatus = iota + 1
	EffectQueued
	EffectDelivered
	EffectUnknown
)

func (e EffectStatus) String() string {
	switch e {
	case EffectNone:
		return "none"
	case EffectQueued:
		return "queued"
	case EffectDelivered:
		return "delivered"
	case EffectUnknown:
		return "unknown"
	}
	return fmt.Sprintf("EffectStatus(%d)", uint8(e))
}

// Valid reports whether e is a declared status.
func (e EffectStatus) Valid() bool { return e >= EffectNone && e <= EffectUnknown }

// ParseEffectStatus is the inverse of EffectStatus.String.
func ParseEffectStatus(s string) (EffectStatus, bool) {
	for _, e := range []EffectStatus{EffectNone, EffectQueued, EffectDelivered, EffectUnknown} {
		if e.String() == s {
			return e, true
		}
	}
	return 0, false
}

// CommandError is the discriminated error union of core v2: Code is the discriminant, Phase and Effect say how far the
// command got, and Reason is the allowlisted human detail. It is a comparable value and implements error.
type CommandError struct {
	Reason string
	Code   ErrorCode
	Phase  ErrorPhase
	Effect EffectStatus
}

// Fail builds a command error.
func Fail(code ErrorCode, phase ErrorPhase, effect EffectStatus, reason string) CommandError {
	return CommandError{Code: code, Phase: phase, Effect: effect, Reason: reason}
}

func (e CommandError) Error() string {
	return fmt.Sprintf("%s (%s, effect %s): %s", e.Code, e.Phase, e.Effect, e.Reason)
}

// Validate requires declared code, phase and effect.
func (e CommandError) Validate() error {
	return require(e.Code.Valid() && e.Phase.Valid() && e.Effect.Valid(), "command error")
}
