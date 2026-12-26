package archtest

import (
	"os"
	"os/exec"
	"testing"
)

// The command is also the client on a Mac. Every other test here is built for Linux, so a package that needs Linux gets into the client without
// one of them being red, and is seen first when a release is built.
func TestTheClientBuildsForAMac(t *testing.T) {
	t.Parallel()
	build := exec.CommandContext(t.Context(), "go", "build", "-mod=vendor", "-o", os.DevNull, "./cmd/frostline") //nolint:gosec // constant arguments
	build.Dir = ".."
	build.Env = append(os.Environ(), "GOOS=darwin", "GOARCH=arm64", "CGO_ENABLED=0")
	if out, err := build.CombinedOutput(); err != nil {
		t.Fatalf("the client does not build for a Mac: %v\n%s", err, out)
	}
}
