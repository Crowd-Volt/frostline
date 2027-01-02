// Package linelook is what `frostline device at FILE:LINE` says to an app and hears from it: where to stop, which variables to read there, and
// what they held. The command works the places out from the build's debug information (cli/atline), the service hands them on
// (service/verbs/observe), and the app's observer reads the variables (runtime/linux-ui-observer/line_look.m).
package linelook

import (
	"encoding/hex"
	"encoding/json"
	"errors"
	"regexp"
	"slices"
)

// What one call may ask for and what an answer may hold: the observer's own bounds are the same or smaller.
const (
	PlacesMost   = 16
	VarsMost     = 60
	TimesMost    = 20
	CallersMost  = 24
	ObjectsMost  = 4000
	WordsMost    = 1 << 18 // instructions of one function
	GenericsMost = 2
	textMost     = 4000
	typeMost     = 2000
)

// Plan is where the app is looked at.
type Plan struct {
	Places []Place `json:"places"`
	Times  int     `json:"times"`
}

// Place is one address: this far into a function of an image.
type Place struct {
	Image    string     `json:"image"`
	Object   string     `json:"object"` // the file it was made from, as the linker named it
	Symbol   string     `json:"symbol"`
	Generics []string   `json:"generics,omitempty"` // expressions for the types a generic function was called with
	Vars     []Variable `json:"vars"`
	Code     Code       `json:"code"`
	Offset   uint64     `json:"offset"`
	Frame    int        `json:"frame"` // the register that holds the frame
}

// Code is what the function's instructions were when they were compiled: a program of another build is told by it. Skip has a bit for each that the
// linker writes anew, and Sum is FNV-1a over the others.
type Code struct {
	Skip  string `json:"skip"`
	Sum   string `json:"sum"`
	Words uint64 `json:"words"`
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
	return !slices.ContainsFunc(p.Places, func(one Place) bool { return !one.good() })
}

func (p *Place) good() bool {
	if p.Image == "" || p.Symbol == "" || p.Object == "" || !short(p.Image, p.Symbol, p.Object) || p.Frame < 0 || p.Frame > 31 {
		return false
	}
	if p.Code.Words == 0 || p.Code.Words > WordsMost || p.Offset&3 != 0 || p.Offset/4 >= p.Code.Words || len(p.Code.Sum) != 16 || !inHex(textMost, p.Code.Sum) {
		return false // the place lies in the function
	}
	if uint64(len(p.Code.Skip)) != (p.Code.Words+7)/8*2 || !inHex(WordsMost/4, p.Code.Skip) {
		return false
	}
	return len(p.Vars) <= VarsMost && len(p.Generics) <= GenericsMost && inHex(textMost, p.Generics...) &&
		!slices.ContainsFunc(p.Vars, func(v Variable) bool {
			return v.Name == "" || !short(v.Name) || len(v.Type) > typeMost || !typeName.MatchString(v.Type) || !inHex(textMost, v.Expr)
		})
}

// typeName is a mangled name of Swift's without the bytes that stand for an address, or one of C's: nothing else is handed to Swift's runtime.
var typeName = regexp.MustCompile(`^[A-Za-z0-9_$.]*$`)

func short(texts ...string) bool {
	for _, t := range texts {
		if len(t) > textMost {
			return false
		}
	}
	return true
}

func inHex(most int, texts ...string) bool {
	for _, t := range texts {
		if _, err := hex.DecodeString(t); err != nil || t == "" || len(t) > most {
			return false
		}
	}
	return true
}
