package rn

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"slices"
	"strings"

	"frostline/cli/selfcall"
)

// ForwardRefusal asks the box `net status`, a read only a forward-permitted token may make, and returns why the token may not
// carry a forward, or "" when it may. A box that cannot be reached is a refusal: nothing was started.
func ForwardRefusal(ctx context.Context, executable, confDir, contextName, device string) string {
	argv := []string{"--context", contextName}
	if device != "" {
		argv = append(argv, "--device", device)
	}
	var out selfcall.Limited
	cmd := exec.CommandContext(ctx, executable, append(argv, "net", "status", "--json")...) // #nosec G204 -- this front, with a fixed read
	cmd.Stdout, cmd.Stderr = &out, nil
	cmd.Env = append(slices.DeleteFunc(os.Environ(), func(entry string) bool { return strings.HasPrefix(entry, "FROSTLINE_") }), "FROSTLINE_CONFIG="+confDir)
	runErr := cmd.Run()
	lines := bytes.Split(bytes.TrimSpace(out.Bytes()), []byte("\n"))
	var answer struct {
		OK      *bool  `json:"ok"`
		Error   string `json:"error"`
		Message string `json:"message"`
	}
	decoded := json.Unmarshal(lines[len(lines)-1], &answer) == nil
	if runErr == nil && (!decoded || answer.OK == nil || *answer.OK) {
		return ""
	}
	if decoded && answer.Message != "" {
		return fmt.Sprintf("this context's token may not carry a forward, so rn up did not start: %s", answer.Message)
	}
	return "the box did not allow `net status` for this token, so rn up did not start"
}
