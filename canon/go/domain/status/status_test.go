package status

import (
	"encoding/json"
	"testing"
)

func TestTruthyIsPythonTruthiness(t *testing.T) {
	for raw, want := range map[string]bool{
		"": false, "null": false, "false": false, `""`: false, "[]": false, "{}": false, "0": false, "0.0": false, "[\n]": false,
		"true": true, `"x"`: true, "1": true, "-0.5": true, "[0]": true, `{"a":null}`: true,
	} {
		if got := truthy(json.RawMessage(raw)); got != want {
			t.Errorf("%q: %v", raw, got)
		}
	}
}

func TestRoundIsPythonRound(t *testing.T) {
	for _, tc := range []struct {
		x    float64
		d    int
		want float64
	}{{0.125, 2, 0.12}, {0.375, 2, 0.38}, {2.675, 2, 2.67}, {1.25, 1, 1.2}, {2.5, 0, 2}, {0.45, 1, 0.5}, {-1.25, 1, -1.2}} {
		if got := Round(tc.x, tc.d); got != tc.want {
			t.Errorf("round(%v, %d) = %v, want %v", tc.x, tc.d, got, tc.want)
		}
	}
}

// A record with a field type the kit never writes is refused whole, never partly reported.
func TestParseSessionRefusesForeignShapes(t *testing.T) {
	for _, raw := range []string{`{"id":"s","state":"ready","variant":7}`, `{"id":"s","state":"ready","supervisor_pid":-1}`,
		`{"state":"ready"}`, `{"id":"s"}`, `{"id":"s","state":"ready","app":[1]}`, `[]`} {
		if _, err := ParseSession([]byte(raw)); err == nil {
			t.Errorf("%s parsed", raw)
		}
	}
}

func TestPyFloatIsPythonRepr(t *testing.T) {
	for f, want := range map[float64]string{5: "5.0", 0.1: "0.1", 1e16: "1e+16", 1e15: "1000000000000000.0", 1234567: "1234567.0",
		1e-5: "1e-05", 0.0001: "0.0001", -2.5: "-2.5", 1.5e300: "1.5e+300"} {
		if got := pyFloat(f); got != want {
			t.Errorf("%v: %q, want %q", f, got, want)
		}
	}
}
