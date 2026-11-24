package wire

import (
	"errors"

	"frostline/internal/strictjson"
)

// MaxDepth bounds the nesting of any frame payload. Deeper payloads are refused before decoding allocates.
const MaxDepth = strictjson.MaxDepth

// ErrProtocol is the class of every framing or payload refusal. A peer that sends one gets its connection closed.
var ErrProtocol = errors.New("wire: protocol error")

type protocolError struct{ reason string }

func (e *protocolError) Error() string   { return "wire: " + e.reason }
func (e *protocolError) Is(t error) bool { return t == ErrProtocol }
func refuse(reason string) error         { return &protocolError{reason} }

// Validate checks that payload is exactly one strict JSON value.
func Validate(payload []byte) error {
	if err := strictjson.Validate(payload); err != nil {
		return refuse(err.Error())
	}
	return nil
}
