package report

import (
	"bytes"
	"encoding/json"
	"regexp"
	"strings"

	"frostline/domain/redact"
)

// bullet is what a secure field shows in place of its text.
const bullet = "•"

var keyedHash = regexp.MustCompile(`^[0-9a-f]{16}$`)

// secureFlags name a ui-tree node as one that holds a secret.
var secureFlags = []string{"secure", "isSecure", "secureTextEntry"}

// RedactSecureTree is redact_secure_json_fields: a ui-tree node that carries a secure marker keeps its bullets and its keyed hash,
// and a plaintext "value" beside the marker is dropped. Data that is no JSON, or has no such node, comes back as it was.
func RedactSecureTree(data []byte) []byte {
	var root json.RawMessage
	if json.Unmarshal(data, &root) != nil {
		return data
	}
	changed := false
	out := walkSecure(root, &changed)
	if !changed {
		return data
	}
	var compact bytes.Buffer
	if json.Compact(&compact, out) != nil {
		return data
	}
	return compact.Bytes()
}

func walkSecure(raw json.RawMessage, changed *bool) json.RawMessage {
	trim := bytes.TrimSpace(raw)
	switch {
	case len(trim) > 0 && trim[0] == '{':
		obj, ok := parseObject(trim)
		if !ok {
			return raw
		}
		if secureNode(obj) {
			if value, has := obj.get("value"); has {
				var text string
				if json.Unmarshal(value, &text) == nil && text != "" && !onlyBullets(text) && !keyedHash.MatchString(text) {
					obj.set("value", json.RawMessage(`"`+redact.Redacted+`"`))
					*changed = true
				}
			}
		}
		for _, key := range obj.keys {
			obj.values[key] = walkSecure(obj.values[key], changed)
		}
		return obj.marshal()
	case len(trim) > 0 && trim[0] == '[':
		var list []json.RawMessage
		if json.Unmarshal(trim, &list) != nil {
			return raw
		}
		parts := make([][]byte, len(list))
		for i, item := range list {
			parts[i] = walkSecure(item, changed)
		}
		return append(append([]byte{'['}, bytes.Join(parts, []byte{','})...), ']')
	}
	return raw
}

func secureNode(obj *object) bool {
	for _, flag := range secureFlags {
		raw, ok := obj.get(flag)
		if !ok {
			continue
		}
		var yes bool
		if json.Unmarshal(raw, &yes) == nil && yes {
			return true
		}
		var text string
		if json.Unmarshal(raw, &text) == nil && text == "True" {
			return true
		}
	}
	return false
}

func onlyBullets(text string) bool { return strings.Trim(text, bullet) == "" }
