package archtest

import (
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"testing"
)

// What the packages of the command may allocate before its main function runs. It was 9.9 MB while they compiled their regular expressions
// there (domain/lazyre), and with it every call cost twice the CPU.
const startBytes = 1_500_000

var initLine = regexp.MustCompile(`(?m)^init (\S+) @.* (\d+) bytes, \d+ allocs$`)

// Every call of the command is a new process, so what its packages do at their start is paid at every tap. The bytes are the same in every run
// and on every machine, the time is not.
func TestTheCommandStartsWithoutWork(t *testing.T) {
	t.Parallel()
	command := filepath.Join(t.TempDir(), "frostline")
	build := exec.CommandContext(t.Context(), "go", "build", "-mod=vendor", "-o", command, "./cmd/frostline") //nolint:gosec // constant arguments
	build.Dir = ".."
	build.Env = append(os.Environ(), "CGO_ENABLED=0")
	if out, err := build.CombinedOutput(); err != nil {
		t.Fatalf("build: %v\n%s", err, out)
	}
	run := exec.CommandContext(t.Context(), command, "--version") //nolint:gosec // built above
	run.Env = append(os.Environ(), "GODEBUG=inittrace=1")
	out, _ := run.CombinedOutput() // the version needs an installed kit, the trace does not
	total, most, by := 0, 0, ""
	rows := initLine.FindAllSubmatch(out, -1)
	for _, row := range rows {
		n, err := strconv.Atoi(string(row[2]))
		if err != nil {
			t.Fatal(err)
		}
		if total += n; n > most {
			most, by = n, string(row[1])
		}
	}
	if len(rows) < 20 {
		t.Fatalf("no trace of the packages' start:\n%s", out)
	}
	if total > startBytes {
		t.Fatalf("the command allocates %d bytes before its main function, at most %d; most of them in %s (%d). Is a pattern compiled there? Use domain/lazyre.",
			total, startBytes, by, most)
	}
}
