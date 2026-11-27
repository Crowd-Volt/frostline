package mcp

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"syscall"
	"testing"

	"frostline/cli/codemode"
)

type failingInvoker struct{ err error }

func (f failingInvoker) Invoke(context.Context, []string, []byte) ([]byte, int, error) {
	return nil, 0, f.err
}

// A tool call that cannot start because the MCP broker unit's task or memory limit is reached says so; another start
// failure keeps the plain message.
func TestExecuteNamesAReachedLimit(t *testing.T) {
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		err         error
		class, says string
	}{
		{fmt.Errorf("fork/exec /kit/front: %w", syscall.EAGAIN), "full", "reached their process or memory limit"},
		{fmt.Errorf("fork/exec /kit/front: %w", syscall.ENOMEM), "full", "reached their process or memory limit"},
		{errors.New("no such file"), "member-cli", "could not start frostline run"},
	} {
		server := &Server{Surface: surface, Invoker: failingInvoker{c.err}}
		got := server.callTool(t.Context(), codemode.ToolExecute, map[string]any{"script": "return 1"})
		if !got.isError || !strings.Contains(got.text, `"error":"`+c.class+`"`) || !strings.Contains(got.text, c.says) {
			t.Errorf("%v: %s", c.err, got.text)
		}
	}
}
