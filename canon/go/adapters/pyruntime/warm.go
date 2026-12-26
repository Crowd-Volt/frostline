package pyruntime

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"

	"frostline/ports"
)

var _ ports.AppWarmer = Runtime{}

// WarmApp implements ports.AppWarmer over the CLI's core-only `_warm-app` step: its last line holds the "warm" and "ls_prep"
// documents, which are all of it that is answered.
func (r Runtime) WarmApp(ctx context.Context, as ports.RunAs, spec *ports.WarmSpec) (ports.Report, error) {
	flags := []string{"--app=" + spec.Path, "--name=" + spec.Name} // `=`: a value that starts with `-` is still a value
	if spec.BundleID != "" {
		flags = append(flags, "--bundle-id="+spec.BundleID)
	}
	if !spec.Warm {
		flags = append(flags, "--no-warm")
	}
	if spec.OwnLocalhost {
		flags = append(flags, "--own-localhost")
	}
	out, err := r.CLI.CaptureStdin(ctx, stepArgv(as, "_warm-app", "", flags, false), as.Env, nil, nil)
	if err != nil {
		return nil, fmt.Errorf("the launch step failed: %w", err)
	}
	lines := bytes.Split(bytes.TrimSpace(out), []byte("\n"))
	var all map[string]json.RawMessage
	if json.Unmarshal(lines[len(lines)-1], &all) != nil {
		return nil, errors.New("the launch step printed no answer")
	}
	answer := ports.Report{}
	for _, k := range []string{"warm", "ls_prep"} {
		if v, ok := all[k]; ok {
			answer[k] = v
		}
	}
	return answer, nil
}
