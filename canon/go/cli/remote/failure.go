package remote

import (
	"errors"
	"fmt"
	"io"
	"net"
	"net/url"

	"frostline/api/https"
	"frostline/cli/lforward"
	"frostline/domain/nextstep"
	"frostline/render"
)

// Failure is what a person is told when a step through a context failed. A zero Code is an error none of this names: the
// front reports it as it is.
type Failure struct {
	Kind    render.ClientErrorKind
	Message string
	Next    nextstep.Step
	Code    int
}

// Explain gives a failed step the typed kind the box gave, or says what the network did, with the next step it implies.
func Explain(verb string, err error) Failure {
	var update *https.UpdateRequired
	var refused *https.RemoteError
	if message, next := unreachable(err); message != "" {
		return Failure{Kind: render.ClientUnreachable, Message: message, Next: next, Code: 1}
	}
	switch {
	case errors.As(err, &update):
		return Failure{Kind: render.ClientUsage, Message: err.Error(), Next: nextstep.Update(""), Code: 2}
	case errors.Is(err, https.ErrAuth):
		code := 2
		if verb == "_forward-agent" {
			code = lforward.ExitTokenRefused // the laptop's forward daemon tells a refused token from a dropped line by this
		}
		return Failure{Kind: render.ClientPermission, Message: "the box refused the token", Next: nextstep.Words("ask the box's admin for a new token"), Code: code}
	case errors.Is(err, https.ErrPin):
		return Failure{Kind: render.ClientUsage, Message: "the box's key does not match the pin", Next: nextstep.Words("check the fingerprint with the box's admin"), Code: 2}
	case errors.As(err, &refused), errors.Is(err, ErrContext):
		code := 2
		if verb == "_forward-agent" && refused != nil && refused.Kind == https.KindScope {
			code = lforward.ExitOutsideScope
		}
		return Failure{Kind: render.ClientUsage, Message: err.Error(), Next: nextstep.Frostline("context", "ls"), Code: code}
	}
	return Failure{}
}

// unreachable is what a person is told when the network failed, not the box: the connection never opened (nothing ran), or
// it dropped under a request (the box may have acted). "" is any other error.
func unreachable(err error) (message string, next nextstep.Step) {
	var transport *url.Error
	if !errors.As(err, &transport) {
		return "", nextstep.Step{}
	}
	var op *net.OpError
	address := transport.URL
	if u, perr := url.Parse(address); perr == nil && u.Host != "" {
		address = u.Host
	}
	if errors.As(err, &op) {
		if op.Op == "dial" && op.Net == "ssh" {
			return fmt.Sprintf("cannot reach the box over ssh (%v), so nothing ran; check this machine's network and that the box is on", op.Err),
				nextstep.Words("then run the command again")
		}
		if op.Op == "dial" {
			return fmt.Sprintf("cannot reach the box at %s (%v), so nothing ran; check this machine's VPN or tailnet and that the box is on", address, op.Err),
				nextstep.Words("then run the command again")
		}
	} else if !transport.Timeout() && !errors.Is(err, io.EOF) && !errors.Is(err, io.ErrUnexpectedEOF) {
		return "", nextstep.Step{} // the box answered with something else, such as a key that is not the pinned one
	}
	return fmt.Sprintf("lost the connection to the box at %s (%v); the command may have run", address, transport.Err), nextstep.Frostline("status").Hint("see what it did before you run it again")
}
