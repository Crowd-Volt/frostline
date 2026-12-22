package schema

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"reflect"
	"strings"
)

// RawArgs is a parsed argument object keyed by the exported argparse destination.
type RawArgs map[string]json.RawMessage

// Arguments is the closed set of generated argument types.
//
//sumtype:decl
type Arguments interface {
	decodedArgs()
}

// EncodeArgs converts parsed arguments to the JSON argument object carried by a call. An argument that was not given is left out: a
// core from before the argument refuses its name, null or not.
func EncodeArgs(verb string, values RawArgs) (json.RawMessage, error) {
	if values == nil {
		values = RawArgs{}
	}
	values = maps.Clone(values)
	maps.DeleteFunc(values, func(_ string, value json.RawMessage) bool { return string(value) == "null" })
	data, err := json.Marshal(values)
	if err != nil {
		return nil, err
	}
	if _, err := DecodeArgs(verb, data); err != nil {
		return nil, err
	}
	return data, nil
}

// DecodeArgs decodes a call's argument object into its generated argument type.
// The frame decoder validates JSON structure and duplicate keys before calling it.
func DecodeArgs(verb string, data json.RawMessage) (Arguments, error) {
	target := newArgs(verb)
	if target == nil {
		return nil, fmt.Errorf("unknown verb %q", verb)
	}
	data = bytes.TrimSpace(data)
	if len(data) == 0 || data[0] != '{' {
		return nil, fmt.Errorf("%s arguments must be a JSON object", verb)
	}
	var fields RawArgs
	if err := json.Unmarshal(data, &fields); err != nil {
		return nil, fmt.Errorf("decode %s arguments: %w", verb, err)
	}
	kind := reflect.TypeOf(target).Elem()
	allowed := make(map[string]struct{}, kind.NumField())
	for i := 0; i < kind.NumField(); i++ {
		name, _, _ := strings.Cut(kind.Field(i).Tag.Get("json"), ",")
		allowed[name] = struct{}{}
	}
	for field := range fields {
		if _, known := allowed[field]; !known {
			return nil, fmt.Errorf("unknown %s argument %q", verb, field)
		}
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(target); err != nil {
		return nil, fmt.Errorf("decode %s arguments: %w", verb, err)
	}
	if _, err := decoder.Token(); err != io.EOF {
		return nil, fmt.Errorf("trailing content in %s arguments", verb)
	}
	return target, nil
}
