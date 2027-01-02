package agentdevice

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"os"
	"strings"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/local"
	"frostline/cli/remote"
	"frostline/schema"
)

// Send is the front's call path for one call: the core on this machine, or serve through the launch's context.
type Send func(ctx context.Context, call *wire.Call, streams local.Streams, artifacts local.ArtifactSink) (wire.Exit, error)

// FrontCore is the Core a launch uses: one verb per call, as this account, on the launch's device, through the front's call
// path. A call carries no environment of this process, and every argument is checked against the verb's schema first.
type FrontCore struct {
	Send   Send
	Device wire.DeviceID
	Origin wire.Origin
}

// Call runs verb with args, and stdin as its standard input when not nil.
func (c *FrontCore) Call(ctx context.Context, verb string, args json.RawMessage, stdin []byte) (Reply, error) {
	if _, err := schema.DecodeArgs(verb, args); err != nil {
		return Reply{}, err
	}
	name, args, err := onWire(verb, args)
	if err != nil {
		return Reply{}, err
	}
	call := &wire.Call{V: wire.Version, ID: wire.CallID(rand.Text()), Verb: name, Args: args, Device: c.Device,
		Reply: wire.ReplyText, Output: wire.OutputJSON, Cwd: "/", Origin: c.Origin}
	var stdout, stderr bytes.Buffer
	noFiles := func(context.Context, wire.Artifact, *os.File) error {
		return errors.New("the adapter takes no artifact files")
	}
	streams := local.Streams{Stdout: &stdout, Stderr: &stderr}
	if stdin != nil {
		streams.Stdin = bytes.NewReader(stdin)
	}
	exit, err := c.Send(ctx, call, streams, noFiles)
	if err != nil {
		return Reply{}, Classify(err)
	}
	return Reply{Code: exit.Code, JSON: lastJSON(stdout.Bytes())}, nil
}

// onWire is the verb as the core serves it: the commands of `net` are one verb there, told apart by its action.
func onWire(verb string, args json.RawMessage) (wire.VerbName, json.RawMessage, error) {
	action, ok := strings.CutPrefix(verb, "net ")
	if !ok {
		return wire.VerbName(verb), args, nil
	}
	fields := map[string]any{}
	if err := json.Unmarshal(args, &fields); err != nil {
		return "", nil, err
	}
	fields["action"] = action
	args, err := json.Marshal(fields)
	return "net", args, err
}

// Classify marks a call error after which the box no longer accepts this caller with ErrFatal: the token refused, out
// of scope, unpinned or revoked, the front too old, or the context removed.
func Classify(err error) error {
	var update *https.UpdateRequired
	if errors.Is(err, https.ErrAuth) || errors.Is(err, https.ErrScope) || errors.Is(err, https.ErrPin) || errors.As(err, &update) ||
		errors.Is(err, remote.ErrContext) {
		return errors.Join(ErrFatal, err)
	}
	return err
}

// lastJSON is a verb's JSON answer: the whole output, else its last line.
func lastJSON(out []byte) []byte {
	out = bytes.TrimSpace(out)
	if json.Valid(out) {
		return out
	}
	if i := bytes.LastIndexByte(out, '\n'); i >= 0 {
		return out[i+1:]
	}
	return out
}

// ParseArgs reads the words after `agent-device`: [--config-out PATH] [-- CMD ARGS...]. problem is a usage refusal.
func ParseArgs(args []string) (configOut string, command []string, problem string) {
	for i := 0; i < len(args); i++ {
		switch arg := args[i]; {
		case arg == "--":
			if len(args[i+1:]) == 0 {
				return "", nil, "name the client to run after --"
			}
			if configOut != "" {
				return "", nil, "--config-out is for the standalone form; the -- CMD form hands the client its URL and secret itself"
			}
			return "", args[i+1:], ""
		case arg == "--config-out" && i+1 < len(args):
			i++
			configOut = args[i]
		case strings.HasPrefix(arg, "--config-out="):
			configOut = strings.TrimPrefix(arg, "--config-out=")
		case arg == "--context" || strings.HasPrefix(arg, "--context="):
			return "", nil, "put --context before agent-device: frostline --context NAME agent-device --device NAME -- CMD"
		default:
			return "", nil, "unknown argument " + arg + ": frostline agent-device --device NAME [--config-out PATH] [-- CMD ARGS...]"
		}
	}
	return configOut, nil, ""
}
