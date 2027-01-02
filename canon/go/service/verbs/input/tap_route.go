package inputverbs

import (
	"bytes"
	"encoding/json"
	"fmt"
	"reflect"
	"slices"
	"strings"

	domaintap "frostline/domain/tap"
	"frostline/schema"
	"frostline/service"
)

// A tap is served by the Go handler unless the call asks for something only the Python tap does. The route is decided per
// call, after the caller is authorised (a call the Go handler may not serve on a deferral goes to Python with its own check)
// and from the decoded arguments, never from the raw argv.

// tapSide says who serves a TapArgs field when the caller sets it.
type tapSide int

const (
	tapGo     tapSide = iota + 1 // the Go tap serves it
	tapPython                    // only the Python tap does, for now
)

// tapFields classifies every field of schema.TapArgs (a function, so the table is not a package variable). A field that is not here is refused, not sent to Python
// (TestEveryTapFieldIsClassified fails when the schema gains one). The Python entries are the listed fallbacks of the root
// ruling 11-26 (inbox/go-core/ROOT-RULING-no-dual-tax-1126.md), each with the port that removes it:
//   - ExpectChange .. ExpectTimeout, ExpectContains, Strict, SurpriseConfig: the evidence workflow (`tap --expect-*`);
//   - Wait, Deadline, Step, Only: the settle-and-OCR variants;
//   - Count: double tap and long press.
//
// A tap that names a LABEL is the Go tap-by-label (TapLabelled) whatever else it sets: it never reaches this table.
func tapFields() map[string]tapSide {
	return map[string]tapSide{
		"Contains": tapGo, "Frames": tapGo, "HoldMs": tapGo, "Index": tapGo, "Out": tapGo, "Scroll": tapGo, "Set": tapGo, "Settle": tapGo, "Text": tapGo, "X": tapGo, "Y": tapGo,
		"ExpectChange": tapPython, "ExpectContains": tapPython, "ExpectTimeout": tapPython,
		"ExpectGone": tapPython, "ExpectVisible": tapPython, "Strict": tapPython,
		"SurpriseConfig": tapPython,
		"Wait":           tapPython, "Deadline": tapPython, "Step": tapPython,
		"Count": tapPython, "Only": tapPython,
	}
}

// tapPythonEnv are the env keys that choose the Python injector or planner for one call.
func tapPythonEnv() []string {
	return []string{"FROSTLINE_PLAN_NATIVE", "FROSTLINE_IOHID_INJECTOR"}
}

// TapRoute decides which implementation serves one tap.
func TapRoute(args service.Args, env map[string]string) (service.Impl, error) {
	typed, ok := typedArgs[schema.TapArgs](args)
	if !ok {
		return "", fmt.Errorf("%w: tap arguments", service.ErrArgs)
	}
	if _, labelled := tapLabelOf(typed); labelled {
		return service.ImplGo, nil // a label is read from the screen's tree, which only the Go core does
	}
	if typed.HoldMs != nil && *typed.HoldMs > domaintap.ControlMaxHoldMS {
		return service.ImplGo, nil // a long press is a plan, which only the Go core sends
	}
	if typed.Frames != nil || typed.Out != nil {
		return service.ImplGo, nil // a filmed tap is played in steps, which only the Go core does, whatever else it sets
	}
	if len(typed.Set) != 0 {
		return service.ImplGo, nil // a value is read from the screen's tree after each touch, which only the Go core does
	}
	for _, key := range tapPythonEnv() {
		if _, set := env[key]; set {
			return service.ImplLegacy, nil
		}
	}
	value := reflect.ValueOf(typed).Elem()
	kind := tapGo
	fields := tapFields()
	for i := range value.NumField() {
		field := value.Field(i)
		name := value.Type().Field(i).Name
		if !tapFieldSet(name, field) {
			continue
		}
		side, known := fields[name]
		if !known {
			return "", fmt.Errorf("%w: tap --%s is not available", service.ErrArgs, strings.ReplaceAll(name, "_", "-"))
		}
		if side == tapPython {
			kind = tapPython
		}
	}
	if typed.X != nil && typed.X.Text != nil { // a reference to a saved screen's row
		kind = tapPython
	}
	if kind == tapPython {
		return service.ImplLegacy, nil
	}
	return service.ImplGo, nil
}

// TapRouteFields lists the TapArgs fields the route classifies, for the test that no field is left out.
func TapRouteFields() []string {
	fields := tapFields()
	names := make([]string, 0, len(fields))
	for name := range fields {
		names = append(names, name)
	}
	slices.Sort(names)
	return names
}

// tapFieldSet says whether the caller asked for this field. The front sends every option with its default (--count 1, --wait 0,
// every switch false, every list null), and those ask for nothing.
func tapFieldSet(name string, field reflect.Value) bool {
	kind := field.Kind()
	if kind == reflect.Slice {
		return field.Len() != 0 && (field.Type() != reflect.TypeFor[json.RawMessage]() || string(bytes.TrimSpace(field.Bytes())) != "null")
	}
	if kind != reflect.Pointer {
		return !field.IsZero()
	}
	if field.IsNil() {
		return false
	}
	inner := field.Elem()
	switch typed := inner.Interface().(type) {
	case schema.NumberOrText:
		switch {
		case typed.Text != nil:
			return *typed.Text != ""
		case typed.Number != nil:
			return *typed.Number != 0
		}
		return false
	case int64:
		return typed != 0 && (name != "Count" || typed != 1)
	}
	return !inner.IsZero()
}
