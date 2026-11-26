package main

import (
	"encoding/json"
	"os/exec"
	"strconv"
	"strings"
	"testing"

	"frostline/domain/observe"
)

// The text is what Python writes: compared with json.dumps over a spread of values, including exponent forms.
func TestPyFloatMatchesPythonJSONDumps(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("python3 is not installed")
	}
	values := []float64{0, 1, 55, 409.0, 0.5, 33.45, 100.35, 1e-4, 9.99e-5, 1e-5, 1.5e-7, 123456789.125, 1e15, 9.999999999999998e15, 1e16, 1.5e17, 1e22, 2.5e-9, 0.30000000000000004}
	args := make([]string, len(values))
	for i, v := range values {
		args[i] = strconv.FormatFloat(v, 'g', -1, 64)
	}
	script := "import json,sys\nprint(json.dumps([float(a) for a in sys.argv[1:]]))"
	out, err := exec.CommandContext(t.Context(), "python3", append([]string{"-I", "-c", script}, args...)...).Output() //nolint:gosec // fixed script, numeric arguments
	if err != nil {
		t.Fatal(err)
	}
	python := strings.Split(strings.Trim(strings.TrimSpace(string(out)), "[]"), ", ")
	for i, v := range values {
		got, marshalErr := json.Marshal(observe.PyFloat(v))
		if marshalErr != nil || string(got) != python[i] {
			t.Errorf("%v: Go %s, Python %s", v, got, python[i])
		}
	}
}
