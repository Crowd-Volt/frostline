package hostfacts

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os/exec"
	"path/filepath"
	"time"

	"frostline/ports"
)

// AutopsyTool runs the kit's autopsy analysis (ports.AutopsyEngine): frostline_autopsy.py reads one request as JSON on its standard
// input, so no secret reaches a command line, and answers on its standard output.
type AutopsyTool struct {
	// Kit is the installed kit's folder.
	Kit string
	// Python runs the tool (default /usr/bin/python3).
	Python string
}

var _ ports.AutopsyEngine = (*AutopsyTool)(nil)

const (
	autopsyTimeout = 60 * time.Second
	autopsyLimit   = 4 << 20
)

type autopsyIn struct {
	Active     json.RawMessage `json:"active"`
	RunDir     string          `json:"run_dir"`
	State      string          `json:"state"`
	Runs       string          `json:"runs"`
	Device     string          `json:"device"`
	ForwardDir string          `json:"forward_dir,omitempty"`
	Secrets    []string        `json:"secrets"`
	Human      bool            `json:"human"`
}

type autopsyOut struct {
	Error   string          `json:"error"`
	Message string          `json:"message"`
	Result  json.RawMessage `json:"result"`
	Human   []string        `json:"human"`
}

// Analyze asks the tool about one run.
func (t *AutopsyTool) Analyze(ctx context.Context, req *ports.AutopsyRequest) (ports.AutopsyAnswer, error) {
	in := autopsyIn{RunDir: req.RunDir, State: req.State, Runs: req.Runs, Device: req.Device, ForwardDir: req.ForwardDir, Human: req.Human,
		Active: json.RawMessage("null")}
	if len(req.Active) != 0 && json.Valid(req.Active) {
		in.Active = req.Active
	}
	for _, s := range req.Secrets {
		in.Secrets = append(in.Secrets, string(s))
	}
	body, err := json.Marshal(in)
	if err != nil {
		return ports.AutopsyAnswer{}, fmt.Errorf("autopsy request: %w", err)
	}
	python := t.Python
	if python == "" {
		python = "/usr/bin/python3"
	}
	ctx, cancel := context.WithTimeout(ctx, autopsyTimeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, python, "-B", filepath.Join(t.Kit, "stack", "tools", "frostline_autopsy.py")) //nolint:gosec // the kit's own tool
	var out, errOut bytes.Buffer
	cmd.Stdin = bytes.NewReader(body)
	cmd.Stdout, cmd.Stderr = &limited{w: &out, left: autopsyLimit}, &limited{w: &errOut, left: 2048}
	if err := cmd.Run(); err != nil {
		return ports.AutopsyAnswer{}, fmt.Errorf("autopsy tool: %w: %s", err, bytes.TrimSpace(errOut.Bytes()))
	}
	var got autopsyOut
	if err := json.Unmarshal(bytes.TrimSpace(out.Bytes()), &got); err != nil {
		return ports.AutopsyAnswer{}, errors.New("autopsy tool answered something that is not JSON")
	}
	return ports.AutopsyAnswer{Error: got.Error, Message: got.Message, Result: got.Result, Human: got.Human}, nil
}
