package runverbs

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"strings"
	"sync"

	"frostline/codemode"
	"frostline/codemode/runjson"
	"frostline/schema"
)

// Ordered is a JSON object of the catalog with its members in document order, as Python's json module keeps them. Its values
// are string, json.Number, bool, nil, []any and *Ordered.
type Ordered struct {
	values map[string]jsonValue
	keys   []string
}

// TowardShape is what a swipe takes that names its direction, d.swipe("up"): no points, and nothing of how the finger moves between them.
func TowardShape() *Ordered {
	return &Ordered{keys: []string{"toward", "fingers?", "settle?", "expect?"}, values: map[string]jsonValue{
		"toward": []any{`"up"`, `"down"`, `"left"`, `"right"`}, "fingers?": []any{"2", "3"}, "settle?": "boolean", "expect?": "Conditions"}}
}

// ProjectShape is what an up takes that names a project folder, d.up({project: "."}): what the rn tool takes, for it is `frostline rn up`.
func ProjectShape() *Ordered {
	return &Ordered{keys: []string{"project", "app?", "port?", "minutes?"}, values: map[string]jsonValue{
		"project": "string", "app?": "string", "port?": "integer", "minutes?": "integer"}}
}

// Keys are the object's keys in order.
func (o *Ordered) Keys() []string {
	if o == nil {
		return nil
	}
	return o.keys
}

// Get is member key, and whether it is there.
func (o *Ordered) Get(key string) (jsonValue, bool) {
	if o == nil {
		return nil, false
	}
	v, ok := o.values[key]
	return v, ok
}

// Text is member key when it is a string, else "".
func (o *Ordered) Text(key string) string {
	v, _ := o.Get(key)
	s, _ := v.(string)
	return s
}

// Object is member key when it is an object.
func (o *Ordered) Object(key string) (*Ordered, bool) {
	v, _ := o.Get(key)
	obj, ok := v.(*Ordered)
	return obj, ok
}

// decodeOrdered reads one JSON value, keeping object member order; a repeated key keeps its first position and its last value.
func decodeOrdered(data []byte) (any, error) {
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.UseNumber()
	v, err := orderedValue(decoder)
	if err != nil {
		return nil, err
	}
	if _, err := decoder.Token(); !errors.Is(err, io.EOF) {
		return nil, errors.New("trailing data after the JSON value")
	}
	return v, nil
}

func orderedValue(decoder *json.Decoder) (any, error) {
	token, err := decoder.Token()
	if err != nil {
		return nil, err
	}
	delim, isDelim := token.(json.Delim)
	if !isDelim {
		return token, nil
	}
	switch delim {
	case '[':
		items := []any{}
		for decoder.More() {
			item, err := orderedValue(decoder)
			if err != nil {
				return nil, err
			}
			items = append(items, item)
		}
		_, err := decoder.Token()
		return items, err
	case '{':
		obj := &Ordered{values: map[string]any{}}
		for decoder.More() {
			keyToken, err := decoder.Token()
			if err != nil {
				return nil, err
			}
			key, _ := keyToken.(string)
			item, err := orderedValue(decoder)
			if err != nil {
				return nil, err
			}
			if _, seen := obj.values[key]; !seen {
				obj.keys = append(obj.keys, key)
			}
			obj.values[key] = item
		}
		_, err := decoder.Token()
		return obj, err
	}
	return nil, fmt.Errorf("unexpected %v", delim)
}

// surfaceOf is the Code Mode surface of the generated contract (CODE.surface()), read once.
var surfaceOf = sync.OnceValues(func() (*Ordered, error) { //nolint:gochecknoglobals // the embedded contract, decoded once
	root, err := decodeOrdered(schema.CodeModeContract())
	if err != nil {
		return nil, err
	}
	contract, _ := root.(*Ordered)
	surface, ok := contract.Object("surface")
	if !ok {
		return nil, errors.New("the code mode contract has no surface")
	}
	if _, ok := surface.Object("methods"); !ok {
		return nil, errors.New("the code mode contract has no methods")
	}
	if _, ok := surface.Object("types"); !ok {
		return nil, errors.New("the code mode contract has no types")
	}
	return surface, nil
})

// surface is the decoded surface; the contract is generated into this binary, so a failure is a build fault and reads as an
// empty surface.
func surface() *Ordered {
	s, err := surfaceOf()
	if err != nil {
		return &Ordered{values: map[string]any{}}
	}
	return s
}

// Methods is CODE.methods(): every device method of the surface by path (d.state.push is "state.push"), in catalog order.
func Methods() *Ordered {
	methods, _ := surface().Object("methods")
	return methods
}

// Method is CODE.methods().get(path).
func Method(path string) (*Ordered, bool) { return Methods().Object(path) }

// types is CODE.surface()['types']: the named shapes method arguments refer to.
func types() *Ordered {
	t, _ := surface().Object("types")
	return t
}

// WaitConditionNames are the conditions the surface's WaitCondition type names (CODE.surface()['types']['WaitCondition']).
func WaitConditionNames() []string {
	v, _ := types().Get("WaitCondition")
	list, _ := v.([]any)
	names := make([]string, 0, len(list))
	for _, item := range list {
		literal, _ := item.(string)
		var name string
		if json.Unmarshal([]byte(literal), &name) == nil {
			names = append(names, name)
		}
	}
	return names
}

// Mismatch is the first property of value that does not fit shape (CODE.mismatch), and false when value fits. A property ""
// means the value itself. A dict value's keys are checked in sorted order (Python checks them in the order the caller wrote).
func Mismatch(value, shape jsonValue) (string, bool) {
	switch s := shape.(type) {
	case []any:
		options := s
		if obj, isObj := value.(runjson.Object); isObj {
			var matching []any
			for _, part := range s {
				if fields, isFields := part.(*Ordered); isFields && identifies(obj, fields) {
					matching = append(matching, part)
				}
			}
			if len(matching) > 0 {
				options = matching
			}
		}
		first, found := "", false
		for _, part := range options {
			prop, bad := Mismatch(value, part)
			if !bad {
				return "", false
			}
			if prop != "" && !found {
				first, found = prop, true
			}
		}
		return first, true
	case *Ordered:
		obj, isObj := value.(runjson.Object)
		if !isObj {
			return "", true
		}
		fields := map[string]bool{}
		for _, key := range s.Keys() { // Keys and Get: a nil *Ordered is an object with no members
			fields[strings.TrimSuffix(key, "?")] = true
		}
		for _, key := range sortedKeys(obj) {
			if !fields[key] {
				return key, true
			}
		}
		for _, key := range s.Keys() {
			name := strings.TrimSuffix(key, "?")
			item, present := obj[name]
			if !present {
				if name == key {
					return name, true
				}
				continue
			}
			member, _ := s.Get(key)
			if prop, bad := Mismatch(item, member); bad {
				if prop != "" {
					return name + "." + prop, true
				}
				return name, true
			}
		}
		return "", false
	case string:
		return mismatchNamed(value, s)
	}
	return "", true
}

// identifies reports a union member whose identifying fields (every required one that is a literal) value has.
func identifies(obj runjson.Object, part *Ordered) bool {
	for _, key := range part.keys {
		if strings.HasSuffix(key, "?") {
			continue
		}
		item, present := obj[key]
		if !present {
			return false
		}
		if kind, isText := part.values[key].(string); isText && strings.HasPrefix(kind, `"`) {
			if _, bad := Mismatch(item, kind); bad {
				return false
			}
		}
	}
	return true
}

func mismatchNamed(value any, shape string) (string, bool) {
	if named, ok := types().Get(shape); ok {
		return Mismatch(value, named)
	}
	list, isList := value.([]any)
	switch {
	case shape == "unknown": // any JSON value: the body of a fake answer
		return "", false
	case shape == "{ [name: string]: string }":
		obj, isObj := value.(runjson.Object)
		for _, item := range obj {
			if _, isText := item.(string); !isText {
				return "", true
			}
		}
		return "", !isObj
	case shape == "GestureSample[][]": // a finger may hold thousands of samples: the box checks them as it checks a gesture file
		return "", !isList
	case strings.HasSuffix(shape, "[]"):
		if !isList || len(list) > 32 {
			return "", true
		}
		for _, item := range list {
			if _, bad := Mismatch(item, strings.TrimSuffix(shape, "[]")); bad {
				return "", true
			}
		}
		return "", false
	case shape == "number":
		f, ok := runjson.Number(value)
		return "", !ok || math.IsInf(f, 0) || math.IsNaN(f)
	case shape == "integer":
		_, ok := runjson.Int(value)
		return "", !ok
	case shape == "boolean":
		_, ok := value.(bool)
		return "", !ok
	case shape == "string":
		_, ok := value.(string)
		return "", !ok
	}
	literal, err := runjson.Decode([]byte(shape))
	if err != nil { // not a shape of the generated contract: nothing fits it
		return "", true
	}
	return "", !sameLiteral(value, literal)
}

// sameLiteral is `type(value) is type(literal) and value == literal` for a JSON literal.
func sameLiteral(value, literal any) bool {
	switch l := literal.(type) {
	case nil:
		return value == nil
	case bool:
		v, ok := value.(bool)
		return ok && v == l
	case string:
		v, ok := value.(string)
		return ok && v == l
	case json.Number:
		if li, isInt := runjson.Int(l); isInt {
			vi, ok := runjson.Int(value)
			return ok && vi == li
		}
		if _, isInt := runjson.Int(value); isInt {
			return false
		}
		lf, _ := runjson.Number(l)
		vf, ok := runjson.Number(value)
		return ok && vf == lf
	}
	return false
}

// RouteSpec is what route_args reads of a method: its fixed selector word, the arguments that are positionals, and its
// options, each an argument key and the CLI flag it becomes ("!flag" negated, "flag=value" when the argument is false, "fields"
// a comma-joined list).
type RouteSpec struct {
	Selector    *string
	Positionals []string
	Options     []KeyFlag
}

// KeyFlag is one option of a method: the argument key and its flag.
type KeyFlag struct {
	Key  string
	Flag string
}

// SpecOf reads a method's RouteSpec. An option whose flag is not a string (a custom method's list) is left out: route_args is
// only called for route methods, whose options are all strings.
func SpecOf(method *Ordered) RouteSpec {
	var spec RouteSpec
	if v, ok := method.Get("selector"); ok {
		s, _ := v.(string)
		spec.Selector = &s
	}
	if v, ok := method.Get("positionals"); ok {
		list, _ := v.([]any)
		for _, item := range list {
			if s, isText := item.(string); isText {
				spec.Positionals = append(spec.Positionals, s)
			}
		}
	}
	if options, ok := method.Object("options"); ok {
		for _, key := range options.keys {
			if flag, isText := options.values[key].(string); isText {
				spec.Options = append(spec.Options, KeyFlag{Key: key, Flag: flag})
			}
		}
	}
	return spec
}

// RouteArgs is CODE.route_args: the {pos, flags} of a typed call's arguments for the method's route.
func RouteArgs(spec RouteSpec, args runjson.Object) runjson.Object {
	positional := []any{}
	if spec.Selector != nil {
		positional = append(positional, *spec.Selector)
	}
	for _, key := range spec.Positionals {
		if v, ok := args[key]; ok {
			positional = append(positional, v)
		}
	}
	flags := runjson.Object{}
	for _, option := range spec.Options {
		value, ok := args[option.Key]
		if !ok {
			continue
		}
		flag := option.Flag
		if strings.Contains(flag, "=") {
			if runjson.IsFalse(value) {
				name, word, _ := strings.Cut(flag[1:], "=")
				flags[name] = word
			}
			continue
		}
		switch {
		case strings.HasPrefix(flag, "!"):
			value = !runjson.Truthy(value)
		case flag == "fields":
			if !runjson.Truthy(value) {
				continue
			}
			list, _ := value.([]any)
			words := make([]string, 0, len(list))
			for _, item := range list {
				words = append(words, fmt.Sprint(item))
			}
			value = strings.Join(words, ",")
		}
		flags[strings.TrimPrefix(flag, "!")] = value
	}
	return runjson.Object{"pos": positional, "flags": flags}
}

// CallDeclaration is the TypeScript declaration of the device method at path (frostline_run.call_declaration), false when
// path is not a string or names no method.
func CallDeclaration(path jsonValue) (string, bool) {
	p, ok := path.(string)
	if !ok {
		return "", false
	}
	s, err := codemode.Load(nil)
	if err != nil {
		return "", false
	}
	return s.Declaration(p)
}

// Entries is CODE.entries(): the documented device methods of a kit with these core capabilities, in catalog order.
func Entries(capabilities []codemode.Capability) ([]codemode.Entry, error) {
	s, err := codemode.Load(capabilities)
	if err != nil {
		return nil, err
	}
	return s.Entries(), nil
}

func sortedKeys(obj runjson.Object) []string {
	keys := make([]string, 0, len(obj))
	for key := range obj {
		keys = append(keys, key)
	}
	sortStrings(keys)
	return keys
}
