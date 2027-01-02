// Package linelook is what `frostline device at FILE:LINE` says to an app and hears from it: where to stop, which variables to read there, and
// what they held. The command works the places out from the build's debug information (cli/atline), the service hands them on
// (service/verbs/observe), and the app's observer reads the variables (runtime/linux-ui-observer/line_look.m).
package linelook

import (
	"encoding/hex"
	"encoding/json"
	"errors"
)

// What one call may ask for and what an answer may hold: the observer's own bounds are the same or smaller.
const (
	PlacesMost  = 16
	VarsMost    = 60
	TimesMost   = 20
	CallersMost = 24
	ObjectsMost = 4000
	textMost    = 4000
)

// Plan is where the app is looked at.
type Plan struct {
	Places []Place `json:"places"`
	Times  int     `json:"times"`
}

// Place is one address: this far into a function of an image.
type Place struct {
	Image    string     `json:"image"`
	Symbol   string     `json:"symbol"`
	Generics []string   `json:"generics,omitempty"` // expressions for the types a generic function was called with
	Vars     []Variable `json:"vars"`
	Offset   uint64     `json:"offset"`
	Frame    int        `json:"frame"` // the register that holds the frame
}

// Variable is one that can be read there: its name, where it is (a DWARF expression), and what it is.
type Variable struct {
	Name string `json:"n"`
	Expr string `json:"e"`
	Type string `json:"t"`
}

// Hit is one time that the app came by.
type Hit struct {
	Thread  string   `json:"thread"`
	Vars    []Value  `json:"vars"`
	Callers []Caller `json:"callers"`
	Place   int      `json:"place"`
	Main    bool     `json:"main"`
}

// Value is what a variable held, in Swift's words. Unread is one that could not be read.
type Value struct {
	Value *string `json:"value,omitempty"`
	Name  string  `json:"name"`
	Cut   bool    `json:"cut,omitempty"`
}

// Caller is one step of the way there, the nearest first.
type Caller struct {
	Name   string
	Symbol string
	Image  string
	Offset uint64
	Own    bool // the app's, not a library of the system
}

var errCaller = errors.New("a caller is [name, the app's own, symbol, offset, image]")

// UnmarshalJSON reads the observer's list.
func (c *Caller) UnmarshalJSON(raw []byte) error {
	var parts []json.RawMessage
	if json.Unmarshal(raw, &parts) != nil || len(parts) != 5 {
		return errCaller
	}
	for i, to := range []any{&c.Name, &c.Own, &c.Symbol, &c.Offset, &c.Image} {
		if json.Unmarshal(parts[i], to) != nil {
			return errCaller
		}
	}
	return nil
}

// MarshalJSON writes it as it came.
func (c *Caller) MarshalJSON() ([]byte, error) {
	return json.Marshal([]any{c.Name, c.Own, c.Symbol, c.Offset, c.Image}) //nolint:wrapcheck // five plain values
}

// Object is one file the program was made from: the image, the object file, the source file the linker names for it.
type Object [3]string

// Good says that a plan can be sent: every number and text is within its bounds, and every expression is one in hex.
func (p *Plan) Good() bool {
	if len(p.Places) == 0 || len(p.Places) > PlacesMost || p.Times < 1 || p.Times > TimesMost {
		return false
	}
	for i := range p.Places {
		one := &p.Places[i]
		if one.Image == "" || one.Symbol == "" || !short(one.Image, one.Symbol) || one.Offset&3 != 0 || one.Offset > 1<<30 || one.Frame < 0 || one.Frame > 31 || len(one.Vars) > VarsMost || !inHex(one.Generics...) {
			return false
		}
		for _, v := range one.Vars {
			if v.Name == "" || !short(v.Name, v.Type) || !inHex(v.Expr) {
				return false
			}
		}
	}
	return true
}

func short(texts ...string) bool {
	for _, t := range texts {
		if len(t) > textMost {
			return false
		}
	}
	return true
}

func inHex(texts ...string) bool {
	for _, t := range texts {
		if _, err := hex.DecodeString(t); err != nil || t == "" || len(t) > textMost {
			return false
		}
	}
	return true
}
