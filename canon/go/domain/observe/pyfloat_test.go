package observe

import (
	"encoding/json"
	"math"
	"testing"
)

func TestPyFloatWritesWholeValuesWithTheirPointZero(t *testing.T) {
	for in, want := range map[float64]string{0: "0.0", 55: "55.0", 55.5: "55.5", -3: "-3.0", 409: "409.0", 0.1: "0.1", 100.3: "100.3",
		1e15: "1000000000000000.0", 1e16: "1e+16", 0.0001: "0.0001", 0.00001: "1e-05", 1.5e-07: "1.5e-07", 123456.789: "123456.789"} {
		got, err := json.Marshal(PyFloat(in))
		if err != nil || string(got) != want {
			t.Errorf("%v: got %s (%v), want %s", in, got, err, want)
		}
	}
	if got, _ := json.Marshal(PyFloat(math.Copysign(0, -1))); string(got) != "-0.0" {
		t.Errorf("negative zero: %s", got)
	}
	for _, bad := range []float64{math.NaN(), math.Inf(1), math.Inf(-1)} {
		if _, err := json.Marshal(PyFloat(bad)); err == nil {
			t.Errorf("%v has no JSON form", bad)
		}
	}
	var wrapped struct {
		X PyFloat `json:"x"`
	}
	wrapped.X = 7
	if body, _ := json.Marshal(wrapped); string(body) != `{"x":7.0}` {
		t.Errorf("in a struct: %s", body)
	}
}
