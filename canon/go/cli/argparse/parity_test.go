package argparse

import (
	"bufio"
	"encoding/json"
	"errors"
	"os/exec"
	"strings"
	"testing"

	"frostline/schema"
)

func TestPythonParity(t *testing.T) {
	_, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("Python supplied by the CLI check environment")
	}
	data, err := exec.CommandContext(t.Context(), "python3", "oracle.py").Output()
	if err != nil {
		var failure *exec.ExitError
		if errors.As(err, &failure) {
			t.Log(string(failure.Stderr))
		}
		t.Fatal(err)
	}

	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	var helps, usageCases, helpDrift, errorDrift int
	scanner := bufio.NewScanner(strings.NewReader(string(data)))
	scanner.Buffer(make([]byte, 4096), 1024*1024)
	for scanner.Scan() {
		var expected struct {
			Name     string
			Help     string
			Error    string
			Args     []string
			Columns  int
			Advanced bool
			Human    bool
		}
		if err := json.Unmarshal(scanner.Bytes(), &expected); err != nil {
			t.Fatal(err)
		}
		if expected.Help != "" {
			helps++
			spec := catalog.Parser(expected.Name)
			if spec == nil {
				t.Fatalf("no grammar for %q", expected.Name)
			}
			got := Help(spec, expected.Columns, expected.Advanced)
			if strings.Join(strings.Fields(got), "") != strings.Join(strings.Fields(expected.Help), "") {
				helpDrift++
				if helpDrift <= 5 {
					t.Logf("%q help width %d advanced %v: %s", expected.Name, expected.Columns, expected.Advanced, firstDifference(got, expected.Help))
				}
			}
			continue
		}
		usageCases++
		_, err := Parse(&catalog, expected.Args, Options{Columns: expected.Columns, JSON: !expected.Human})
		var usage *UsageError
		ok := errors.As(err, &usage)
		var got string
		if ok && usage != nil && usage.ExitCode() == 2 {
			got = usage.JSON()
			if expected.Human {
				got = usage.Human(true, true)
			}
		}
		if got != expected.Error {
			errorDrift++
			if errorDrift <= 12 {
				t.Logf("%q error width %d human %v: %s", expected.Args, expected.Columns, expected.Human, firstDifference(got, expected.Error))
			}
		}
	}
	if err := scanner.Err(); err != nil {
		t.Fatal(err)
	}
	t.Logf("help matched %d/%d, errors matched %d/%d", helps-helpDrift, helps, usageCases-errorDrift, usageCases)
	if helpDrift > 0 || errorDrift > 0 || helps == 0 || usageCases == 0 {
		t.Fail()
	}
}

func firstDifference(got, want string) string {
	linesGot, linesWant := strings.Split(got, "\n"), strings.Split(want, "\n")
	for i := 0; i < min(len(linesGot), len(linesWant)); i++ {
		if linesGot[i] != linesWant[i] {
			return "got " + linesGot[i] + "\nwant " + linesWant[i]
		}
	}
	return "got " + got + "\nwant " + want
}
