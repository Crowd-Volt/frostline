package codemode

import (
	"slices"
	"strconv"
)

// Record is a JSON value read and written as Python's json module does: key order kept, the last of repeated keys
// wins, numbers printed as Python prints the int or float it made of them. The MCP server rewrites run results with it.
type Record struct{ v *value }

// ParseRecord reads JSON as json.loads does.
func ParseRecord(data []byte) (*Record, error) {
	v, err := decodeWith(data, lastDuplicateWins)
	if err != nil {
		return nil, err
	}
	return &Record{v: v}, nil
}

// NewObject starts an empty object.
func NewObject() *Record { return &Record{v: &value{kind: kindObject}} }

// IsObject reports whether the record is a JSON object.
func (r *Record) IsObject() bool { return r != nil && r.v.kind == kindObject }

// Has reports whether the object has key.
func (r *Record) Has(key string) bool { return r.v.has(key) }

// Text is the string member key, or "".
func (r *Record) Text(key string) string { return r.v.text(key) }

// IsTrue reports whether member key is JSON true (Python's `is True`).
func (r *Record) IsTrue(key string) bool {
	found := r.v.get(key)
	return found.kind == kindBool && found.boolean
}

// Truthy is Python truthiness of member key.
func (r *Record) Truthy(key string) bool { return truthy(r.v.get(key)) }

// Number is member key's source literal when it is a number.
func (r *Record) Number(key string) (string, bool) {
	found := r.v.get(key)
	return found.str, found.kind == kindNumber
}

// SetBool sets member key, keeping its position or appending it.
func (r *Record) SetBool(key string, b bool) { r.set(key, &value{kind: kindBool, boolean: b}) }

// SetString sets member key to a string.
func (r *Record) SetString(key, s string) { r.set(key, str(s)) }

// SetInt sets member key to an integer.
func (r *Record) SetInt(key string, n int64) { r.set(key, num(strconv.FormatInt(n, 10))) }

// SetFloat sets member key to a float, printed as Python's repr prints it.
func (r *Record) SetFloat(key string, f float64) {
	r.set(key, num(strconv.FormatFloat(f, 'e', -1, 64)))
}

// SetNull sets member key to null.
func (r *Record) SetNull(key string) { r.set(key, &value{kind: kindNull}) }

// SetRecord sets member key to another record.
func (r *Record) SetRecord(key string, other *Record) { r.set(key, other.v) }

func (r *Record) set(key string, v *value) {
	for i := range r.v.members {
		if r.v.members[i].key == key {
			r.v.members[i].value = v
			return
		}
	}
	r.v.members = append(r.v.members, member{key: key, value: v})
}

// Pop removes member key and returns its items when it is a list (dict.pop(key, [])).
func (r *Record) Pop(key string) []*Record {
	index := slices.IndexFunc(r.v.members, func(m member) bool { return m.key == key })
	if index < 0 {
		return nil
	}
	removed := r.v.members[index].value
	r.v.members = slices.Delete(r.v.members, index, index+1)
	items := make([]*Record, 0, len(removed.items))
	for _, item := range removed.items {
		items = append(items, &Record{v: item})
	}
	return items
}

// Get returns member key (a JSON null when absent).
func (r *Record) Get(key string) *Record { return &Record{v: r.v.get(key)} }

// JSON renders the record with a json.dumps style.
func (r *Record) JSON(style JSONStyle) string { return r.v.render(style) }

// CheckFiles is verbs.json code_mode.check_files: the check-file suffixes and their languages, and the size limit.
func (s *Surface) CheckFiles() (map[string]string, int) {
	contract := s.contract.get("check_files")
	kinds := map[string]string{}
	for _, m := range contract.get("kinds").members {
		kinds[m.key] = m.value.str
	}
	limit, err := parseInteger(contract.get("max_bytes"))
	if err != nil {
		limit = MaxScriptBytes
	}
	return kinds, limit
}

// StringList is a JSON list of strings.
func StringList(items []string) *Record { return &Record{v: strs(items)} }

// Quote renders a string as json.dumps does (ensure_ascii when ascii).
func Quote(s string, ascii bool) string { return pythonString(s, ascii) }
