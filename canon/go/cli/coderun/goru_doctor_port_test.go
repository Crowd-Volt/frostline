//go:build linux

package coderun

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/codemode/runjson"
)

// test_goru_containment.ContainedWorker.test_doctor_self_check_starts_the_real_worker_without_user_namespaces: `frostline
// doctor`'s row starts the real contained worker (FROSTLINE_TEST_GORU), also where unprivileged user namespaces are denied.

// hdKit is a kit folder holding a copy of the worker and its pin, where the doctor looks for them.
func hdKit(t *testing.T, goru string) string {
	t.Helper()
	kit := t.TempDir()
	tools := filepath.Join(kit, "stack", "tools")
	if err := os.MkdirAll(tools, 0o700); err != nil {
		t.Fatal(err)
	}
	for _, suffix := range []string{"", ".sha256"} {
		raw, err := os.ReadFile(goru + suffix) // #nosec G304 -- the test's worker build
		if err != nil {
			t.Fatal(err)
		}
		written := os.WriteFile(Goru(kit)+suffix, raw, 0o700) // #nosec G306 -- an executable test file
		if written != nil {
			t.Fatal(written)
		}
	}
	return kit
}

// TestGoruDoctorChild is the self-check in a process of its own, so a stand-in can deny user namespaces to all of it.
func TestGoruDoctorChild(t *testing.T) {
	kit := os.Getenv("FROSTLINE_TEST_DOCTOR_KIT")
	if kit == "" {
		t.Skip("the doctor test's child only")
	}
	self, _ := os.Executable()
	_, _ = os.Stdout.WriteString("DOCTOR-ROW " + string(runjson.Encode(SandboxCheck(context.Background(), kit, self))) + "\n")
}

func TestGoruDoctorSelfCheckStartsTheRealWorker(t *testing.T) {
	goru := os.Getenv("FROSTLINE_TEST_GORU")
	if goru == "" {
		t.Skip("requires a built frostline-goru worker (FROSTLINE_TEST_GORU)")
	}
	kit := hdKit(t, goru)
	t.Setenv("XDG_STATE_HOME", t.TempDir())
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	row := SandboxCheck(context.Background(), kit, self)
	if row["status"] != "ok" && row["status"] != "warn" {
		t.Fatalf("the doctor row %v", row)
	}
	cc, err := exec.LookPath("cc")
	if err != nil {
		t.Skip("needs a native compiler for the user-namespace stand-in")
	}
	nouserns := filepath.Join(t.TempDir(), "nouserns")
	source := filepath.Join("..", "..", "..", "stack", "tools", "tests", "fixtures", "nouserns.c")
	compile := exec.CommandContext(context.Background(), cc, "-O2", source, "-o", nouserns) // #nosec G204 -- the test's compiler
	if said, err := compile.CombinedOutput(); err != nil {
		t.Fatalf("cc: %v %s", err, said)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	child := exec.CommandContext(ctx, nouserns, self, "-test.run=^TestGoruDoctorChild$") // #nosec G204 -- this test binary
	child.Env = append(os.Environ(), "FROSTLINE_TEST_DOCTOR_KIT="+kit)
	said, _ := child.Output()
	var got runjson.Object
	for _, line := range strings.Split(string(said), "\n") {
		if text, found := strings.CutPrefix(line, "DOCTOR-ROW "); found {
			got, _ = runjson.DecodeObject([]byte(text))
		}
	}
	if got["status"] != "ok" && got["status"] != "warn" || !strings.Contains(runjson.Text(got["saw"]), "no user namespace") {
		t.Fatalf("the doctor row without user namespaces %v\n%s", got, said)
	}
}
