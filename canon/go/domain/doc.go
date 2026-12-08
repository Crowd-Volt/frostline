// Package domain is the pure core of Frostline: values and the state machines that decide what a call does.
//
// The subpackages port core v2's Python domain (canon/stack/tools/frostline_domain, now deleted; testdata/oracle keeps its
// recorded answers) one to one:
//
//   - model: validated values, sealed unions and the command error union.
//   - machine: transition tables and the illegal-transition error every machine shares.
//   - budget: app-time to host-time conversion, deadline bounding and exhaustion.
//   - tap: coordinate tap planning (plan_tap).
//   - settle: post-action settlement (advance).
//   - lifecycle: session lifecycle transitions and generation-scoped effects.
//   - request: durable intent, injection and receipt delivery for one mutation.
//
// Rules: no I/O, no clock, no globals other than immutable tables. Closed unions are sealed interfaces (an unexported
// marker method) checked by go-check-sumtype, and switches over enums are checked by exhaustive. Every machine is a
// machine.Table, and a pair that is not in the table returns *machine.IllegalTransition.
package domain
