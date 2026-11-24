package schema

import (
	"encoding/json"
	"errors"
)

// NumberOrText holds a numeric argument or its unit-bearing spelling.
type NumberOrText struct {
	Text   *string
	Number *float64
}

// UnmarshalJSON reads the numeric or string form of a CLI value.
func (value *NumberOrText) UnmarshalJSON(data []byte) error {
	if len(data) > 0 && data[0] == '"' {
		var text string
		if err := json.Unmarshal(data, &text); err != nil {
			return err
		}
		*value = NumberOrText{Text: &text}
		return nil
	}
	var number *float64
	if err := json.Unmarshal(data, &number); err != nil {
		return err
	}
	if number == nil {
		return errors.New("expected a number or text")
	}
	*value = NumberOrText{Number: number}
	return nil
}

// MarshalJSON writes the active form of the CLI value.
func (value NumberOrText) MarshalJSON() ([]byte, error) {
	switch {
	case value.Number != nil && value.Text == nil:
		return json.Marshal(value.Number)
	case value.Text != nil && value.Number == nil:
		return json.Marshal(value.Text)
	default:
		return nil, errors.New("argument must have one numeric or text value")
	}
}

// LaunchArg is either verbatim launch text or a reference to a named secret.
type LaunchArg struct {
	Text   *string
	Secret *string
}

// UnmarshalJSON reads the two forms produced by the ordered argument action.
func (arg *LaunchArg) UnmarshalJSON(data []byte) error {
	if len(data) > 0 && data[0] == '"' {
		var text string
		if err := json.Unmarshal(data, &text); err != nil {
			return err
		}
		*arg = LaunchArg{Text: &text}
		return nil
	}
	var object map[string]json.RawMessage
	if err := json.Unmarshal(data, &object); err != nil {
		return err
	}
	var secret *string
	if len(object) != 1 || json.Unmarshal(object["secret"], &secret) != nil || secret == nil {
		return errors.New("expected launch text or a named secret")
	}
	*arg = LaunchArg{Secret: secret}
	return nil
}

// MarshalJSON writes the original launch-argument form.
func (arg LaunchArg) MarshalJSON() ([]byte, error) {
	switch {
	case arg.Text != nil && arg.Secret == nil:
		return json.Marshal(arg.Text)
	case arg.Secret != nil && arg.Text == nil:
		return json.Marshal(map[string]string{"secret": *arg.Secret})
	default:
		return nil, errors.New("launch argument must have text or one secret reference")
	}
}
