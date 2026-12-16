//go:build linux

package coderun

import (
	"bytes"
	"context"
	"io"
	"os"
	"strconv"
	"strings"
	"testing"

	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
)

// test_run_artifacts (REVIEW-goru-jail finding 1): a front that sends a delegated authority without its name and id fails the
// run (permission) before any worker starts or any inner call is made.
func TestAFrontThatSendsNoNameAndIDFailsTheRunBeforeAnyWorkerStarts(t *testing.T) {
	authority := `{"uid": ` + strconv.Itoa(os.Getuid()) + `, "scopes": ["drive"], "devices": ["test1"]}`
	called := 0
	front := func(context.Context, []string, []string, []byte, io.Writer) int {
		called++
		return 0
	}
	r := &Runner{Front: front, Environ: []string{"PATH=/usr/bin", runpolicy.MCPAuthEnv + "=" + authority}, UID: os.Getuid(),
		Kit: t.TempDir()} // no worker in the kit: a run that got that far would fail otherwise
	var stdout bytes.Buffer
	code := r.Run(context.Background(), &Call{Stdin: strings.NewReader("d.look()"), Stdout: &stdout, Stderr: io.Discard,
		Words: []string{"-"}, JSON: true})
	lines := strings.Split(strings.TrimSpace(stdout.String()), "\n")
	out, _ := runjson.DecodeObject([]byte(lines[len(lines)-1]))
	if code == 0 || out["error"] != "permission" || called != 0 {
		t.Fatalf("exit %d, %d inner calls, %s", code, called, stdout.String())
	}
}
