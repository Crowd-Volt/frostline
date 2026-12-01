package autopsy

import (
	_ "embed"
	"encoding/json"
	"strings"
	"testing"
)

// The JSON reader must accept and refuse what Python's json.loads does, and write what json.dumps writes.
func TestParseJSONIsPythons(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		in   string
		want string
		ok   bool
	}{
		{"{\"a\":1}", "{\"a\":1}", true},
		{" [1, 2.5, -0, 1e3, 1E-2, \"x\"] ", "[1,2.5,0,1000.0,0.01,\"x\"]", true},
		{"01", "", false},
		{"1.", "", false},
		{".5", "", false},
		{"-", "", false},
		{"+1", "", false},
		{"NaN", "NaN", true},
		{"Infinity", "Infinity", true},
		{"-Infinity", "-Infinity", true},
		{"[NaN]", "[NaN]", true},
		{"{\"a\":1,}", "", false},
		{"[1,]", "", false},
		{"'a'", "", false},
		{"\"\\u00e9\\ud83d\\ude00\"", "\"é😀\"", true},
		{"\"\\x\"", "", false},
		{"\"a\nb\"", "", false},
		{"\"a\\nb\"", "\"a\\nb\"", true},
		{"tru", "", false},
		{"true false", "", false},
		{"{}", "{}", true},
		{"[]", "[]", true},
		{"{\"a\":{\"a\":2},\"a\":3}", "{\"a\":3}", true},
		{"123456789012345678901234567890", "123456789012345678901234567890", true},
		{"1e999", "Infinity", true},
		{"-1e999", "-Infinity", true},
		{"\"\"", "\"\"", true},
		{"  ", "", false},
		{"", "", false},
		{"\ufeff{}", "", false},
		{"{\"b\":1,\"a\":[true,null]}", "{\"b\":1,\"a\":[true,null]}", true},
		{"[1e5, 1.5e-7, 12345678901234567.0]", "[100000.0,1.5e-07,1.2345678901234568e+16]", true},
	} {
		v, err := parseJSON(c.in)
		if (err == nil) != c.ok {
			t.Errorf("parseJSON(%q): error %v, want ok=%v", c.in, err, c.ok)
			continue
		}
		if c.ok {
			if got := string(marshal(v)); got != c.want {
				t.Errorf("parseJSON(%q) writes %s, want %s", c.in, got, c.want)
			}
		}
	}
}

// repr() of the values a session record can hold.
func TestReprIsPythons(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		v    value
		want string
	}{
		{nil, "None"},
		{true, "True"},
		{false, "False"},
		{int64(0), "0"},
		{int64(-3), "-3"},
		{float64(1.0), "1.0"},
		{float64(0.1), "0.1"},
		{float64(1e+16), "1e+16"},
		{float64(1e-05), "1e-05"},
		{float64(123456789.123), "123456789.123"},
		{"a", "'a'"},
		{"it's", "\"it's\""},
		{"say \"hi\"", "'say \"hi\"'"},
		{"both ' and \"", "'both \\' and \"'"},
		{"tab\t\n\u0001é", "'tab\\t\\n\\x01é'"},
		{[]value{int64(1), "a", nil}, "[1, 'a', None]"},
		{NewObj("a", []value{int64(1), NewObj("b", int64(2))}, "c", nil), "{'a': [1, {'b': 2}], 'c': None}"},
	} {
		if got := pyRepr(c.v); got != c.want {
			t.Errorf("repr = %s, want %s", got, c.want)
		}
	}
	if got := pyStr("it's"); got != "it's" {
		t.Errorf("str of a string is the string: %q", got)
	}
}

func TestSplitLinesIsPythons(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		in   string
		want []string
	}{
		{"a\nb", []string{"a", "b"}},
		{"a\r\nb\r", []string{"a", "b"}},
		{"a\n\nb\n", []string{"a", "", "b"}},
		{"a\x0bb\x0cc\x1cd\u0085e\u2028f", []string{"a", "b", "c", "d", "e", "f"}},
		{"", nil},
		{"\n", []string{""}},
	} {
		got := splitLines(c.in)
		if strings.Join(got, "|") != strings.Join(c.want, "|") || len(got) != len(c.want) {
			t.Errorf("splitLines(%q) = %q, want %q", c.in, got, c.want)
		}
	}
}

func TestIntegersAreRead(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		in   string
		want int64
		ok   bool
	}{
		{"12", 12, true}, {" 12 ", 12, true}, {"-3", -3, true}, {"0x1f", 31, true}, {"0X1F", 31, true}, {"1_000", 1000, true}, {"0x_ff", 255, true},
		{"1__0", 0, false}, {"_1", 0, false}, {"", 0, false}, {"0x", 0, false}, {"abc", 0, false}, {"12a", 0, false}, {"+7", 7, true},
		{strings.Repeat("1", 33), 0, false},
	} {
		got, ok := parseInt(c.in)
		if got != c.want || ok != c.ok {
			t.Errorf("parseInt(%q) = %d, %v, want %d, %v", c.in, got, ok, c.want, c.ok)
		}
	}
}

//go:embed testdata/json_oracle.json
var jsonOracle []byte

// 1500 mutations of JSON documents: what Python's reader took, and what it made of it, the Go reader takes the same way.
func TestParseJSONOnMutatedTexts(t *testing.T) {
	t.Parallel()
	var cases []struct {
		In  string `json:"in"`
		Out string `json:"out"`
		OK  bool   `json:"ok"`
	}
	if err := json.Unmarshal(jsonOracle, &cases); err != nil {
		t.Fatal(err)
	}
	for _, c := range cases {
		v, err := parseJSON(c.In)
		if (err == nil) != c.OK {
			t.Errorf("parseJSON(%q): error %v, Python ok=%v", c.In, err, c.OK)
			continue
		}
		if c.OK && string(marshal(v)) != c.Out {
			t.Errorf("parseJSON(%q) writes %s, Python %s", c.In, marshal(v), c.Out)
		}
	}
}

// An integer of thousands of digits is refused as Python refuses it, not converted (the conversion is quadratic: REVIEW-E1-autopsy-security M1).
func TestHugeIntegersAreRefused(t *testing.T) {
	t.Parallel()
	if _, err := parseJSON(strings.Repeat("9", 4301)); err == nil {
		t.Error("4301 digits were read")
	}
	if _, err := parseJSON(strings.Repeat("9", 4300)); err != nil {
		t.Errorf("4300 digits refused: %v", err)
	}
	if _, err := parseJSON("[" + strings.Repeat("9", 6_000_000) + "]"); err == nil {
		t.Error("6 million digits were read")
	}
}
