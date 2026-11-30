package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"

	"frostline/api/local"
	"frostline/service"
)

// CLI runs the Python CLI for one internal step and returns what it printed (adapters/pyruntime).
type CLI interface {
	Capture(ctx context.Context, argv []string, env map[string]string, account string) ([]byte, error)
}

// WarmThrough is the Warmer that asks the Python CLI's `_warm-app` for the first launch and the LaunchServices prep of one
// filed app, as the caller who added it. It answers the "warm" and "ls_prep" keys the CLI printed.
func WarmThrough(cli CLI) Warmer {
	return func(ctx context.Context, c *service.Request, in WarmApp) (map[string]json.RawMessage, error) {
		var argv []string
		if c.Device != "" {
			argv = append(argv, "--device", string(c.Device))
		}
		argv = append(argv, "_warm-app", "--app", in.Path, "--name", in.Name)
		if in.BundleID != "" {
			argv = append(argv, "--bundle-id", in.BundleID)
		}
		if !in.Warm {
			argv = append(argv, "--no-warm")
		}
		account := c.Principal.Account
		if c.Principal.Role == local.RoleService {
			account = ""
		}
		out, err := cli.Capture(ctx, argv, c.Env, account)
		if err != nil {
			return nil, fmt.Errorf("the launch step failed: %w", err)
		}
		lines := bytes.Split(bytes.TrimSpace(out), []byte("\n"))
		var all map[string]json.RawMessage
		if len(lines) == 0 || json.Unmarshal(lines[len(lines)-1], &all) != nil {
			return nil, fmt.Errorf("the launch step printed no answer")
		}
		answer := map[string]json.RawMessage{}
		for _, k := range []string{"warm", "ls_prep"} {
			if v, ok := all[k]; ok {
				answer[k] = v
			}
		}
		return answer, nil
	}
}
