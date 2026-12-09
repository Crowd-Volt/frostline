package autopsy

import (
	"bytes"
	"regexp"

	"frostline/domain/redact"
)

// tabVariable is a NAME<TAB>value line, the shape of a launch's child-variable file (frames/.fl-child-env), which the
// assignment rules of redact.Scrub (name=value, name: value) do not see.
var tabVariable = regexp.MustCompile(`(?m)^([A-Za-z_][A-Za-z0-9_]*)\t[^\n]*`)

// scrubber hides what must not reach an answer: the known secret values and the shapes of secrets.
type scrubber struct{ secrets [][]byte }

// bytes is scrub_bytes: a text with a private key or a text command in it is hidden whole.
func (s scrubber) bytes(data []byte) []byte {
	if len(data) == 0 {
		return data
	}
	if bytes.Contains(data, []byte("-----BEGIN")) && bytes.Contains(data, []byte("PRIVATE KEY-----")) || bytes.Contains(data, []byte("frostline-text-cmd ")) {
		return []byte(redact.Redacted)
	}
	return tabVariable.ReplaceAll(redact.Scrub(data, s.secrets, false), []byte("${1}\t"+redact.Redacted))
}

// str is scrub_str: nil for nothing, else the text of v with its secrets hidden and cut to maxLen characters (maxLen < 0: not cut).
// A value longer than a log line is not shown at all: a cut could end inside a secret.
func (s scrubber) str(v value, maxLen int) value {
	if v == nil {
		return nil
	}
	return s.text(pyStr(v), maxLen)
}

func (s scrubber) text(text string, maxLen int) string {
	if chars(text) > maxLineBytes || len(text) > maxLineBytes {
		return cutTo(redact.Redacted, maxLen)
	}
	cleaned := redact.DecodeReplace(s.bytes([]byte(text)))
	if maxLen >= 0 && chars(cleaned) > maxLen {
		if maxLen > 3 {
			return head(cleaned, maxLen-3) + "..."
		}
		return head(cleaned, maxLen)
	}
	return cleaned
}

func cutTo(s string, maxLen int) string {
	if maxLen < 0 {
		return s
	}
	return head(s, maxLen)
}

// recursive is _scrub_recursive: every string of the answer, whatever it holds.
func (s scrubber) recursive(v value) value {
	switch v := v.(type) {
	case string:
		return s.text(v, -1)
	case []value:
		out := make([]value, len(v))
		for i, x := range v {
			out[i] = s.recursive(x)
		}
		return out
	case *Obj:
		if v == nil {
			return nil
		}
		out := NewObj()
		for _, k := range v.keys {
			out.Set(s.text(k, -1), s.recursive(v.m[k]))
		}
		return out
	}
	return v
}
