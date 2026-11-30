package report

import (
	"bytes"
	"encoding/json"
	"io"
	"strings"
)

// object is a JSON object that keeps its keys in the order they were written, as Python's dicts do; its values stay as the bytes
// they were.
type object struct {
	values map[string]json.RawMessage
	keys   []string
}

// parseObject reads data as one JSON object.
func parseObject(data []byte) (*object, bool) {
	dec := json.NewDecoder(bytes.NewReader(data))
	tok, err := dec.Token()
	if d, ok := tok.(json.Delim); err != nil || !ok || d != '{' {
		return nil, false
	}
	o := &object{values: map[string]json.RawMessage{}}
	for dec.More() {
		keyTok, err := dec.Token()
		key, ok := keyTok.(string)
		if err != nil || !ok {
			return nil, false
		}
		var raw json.RawMessage
		if dec.Decode(&raw) != nil {
			return nil, false
		}
		if _, dup := o.values[key]; !dup {
			o.keys = append(o.keys, key)
		}
		o.values[key] = raw
	}
	if _, err := dec.Token(); err != nil {
		return nil, false
	}
	if _, err := dec.Token(); err != io.EOF {
		return nil, false
	}
	return o, true
}

func (o *object) get(key string) (json.RawMessage, bool) { v, ok := o.values[key]; return v, ok }

func (o *object) set(key string, raw json.RawMessage) {
	if _, ok := o.values[key]; !ok {
		o.keys = append(o.keys, key)
	}
	o.values[key] = raw
}

// marshal is Python's json.dumps(separators=(",", ":"), ensure_ascii=False): the same keys in the same order, the values untouched
// but for the spaces after their separators.
func (o *object) marshal() []byte {
	var out bytes.Buffer
	out.WriteByte('{')
	for i, key := range o.keys {
		if i > 0 {
			out.WriteByte(',')
		}
		k, _ := json.Marshal(key)
		out.Write(unescape(k))
		out.WriteByte(':')
		var compact bytes.Buffer
		if json.Compact(&compact, o.values[key]) == nil {
			out.Write(compact.Bytes())
		} else {
			out.Write(o.values[key])
		}
	}
	out.WriteByte('}')
	return out.Bytes()
}

// unescape undoes the HTML escapes json.Marshal adds, which Python's does not.
func unescape(b []byte) []byte {
	s := strings.NewReplacer(`<`, "<", `>`, ">", `&`, "&").Replace(string(b))
	return []byte(s)
}

func stringList(raw json.RawMessage) ([]string, bool) {
	var list []json.RawMessage
	if json.Unmarshal(raw, &list) != nil {
		return nil, false
	}
	out := make([]string, len(list))
	for i, item := range list {
		var s string
		if json.Unmarshal(item, &s) == nil {
			out[i] = s
			continue
		}
		out[i] = strings.TrimSpace(string(item)) // Python's str() of a number or a word
	}
	return out, true
}

func marshalStrings(list []string) json.RawMessage {
	var out bytes.Buffer
	out.WriteByte('[')
	for i, s := range list {
		if i > 0 {
			out.WriteByte(',')
		}
		var one bytes.Buffer
		e := json.NewEncoder(&one)
		e.SetEscapeHTML(false)
		_ = e.Encode(s)
		out.Write(bytes.TrimRight(one.Bytes(), "\n"))
	}
	out.WriteByte(']')
	return out.Bytes()
}
