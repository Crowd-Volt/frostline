package main

import (
	"bytes"
	"context"
	"encoding/json"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/cli/local"
)

// A command that finds no core prints the core's own reason and the command that shows the rest, to a person and to a program.
func TestACommandSaysWhyTheCoreEnded(t *testing.T) {
	const message, next = "Frostline's service is not running: open state store: the disk is full", "journalctl --user -u frostline-core.service -n 20"
	run := func(terminal bool, argv ...string) (code int, stdout, stderr string) {
		var out, err bytes.Buffer
		front := frontend{tty: wire.TTY{Stdout: terminal, Stderr: terminal, Cols: 80}, stdout: &out, stderr: &err, getenv: func(string) string { return "" }, lookupEnv: func(string) (string, bool) { return "", false },
			client: local.Client{Socket: filepath.Join(t.TempDir(), "none.sock"), Ended: func(context.Context) string { return "open state store: the disk is full" }}}
		return front.run(t.Context(), argv), out.String(), err.String()
	}
	code, stdout, stderr := run(true, "status")
	if code != 1 || stdout != "" || !strings.Contains(stderr, message) || !strings.Contains(stderr, next) {
		t.Errorf("a person: code %d, stdout %q, stderr %q", code, stdout, stderr)
	}
	code, stdout, stderr = run(false, "status")
	var said struct {
		Error, Message, Next string
		OK                   bool
	}
	if err := json.Unmarshal([]byte(stdout), &said); err != nil || code != 1 || said.OK || said.Error != "unreachable" || said.Message != message || said.Next != next {
		t.Errorf("a program: code %d, %+v, %v, stdout %q, stderr %q", code, said, err, stdout, stderr)
	}
}
