package each

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"slices"
	"strings"
	"syscall"
	"time"

	"frostline/cli/argparse"
	"frostline/internal/events"
)

// grace is how long past its own run limit a child run may take to answer before it is killed.
const grace = 30 * time.Second

// requestMax bounds the broker's request: the callback's source and its args, 64 KiB each, and the rest.
const requestMax = 256 << 10

// Front answers the front words this package owns, and says whether ARGV was one of them: `frostline _each` (fl.each, from a Code
// Mode run's broker: the request on stdin) and `frostline run ... --device a --device b` (the same run on each device). Every
// child is the front at its own path, run as this caller with this process's environment, so the caller's agent session and its
// custody go with each.
func Front(ctx context.Context, argv []string, stdin io.Reader, stdout io.Writer, stdoutTTY bool, getenv func(string) string) (int, bool) {
	if len(argv) == 1 && argv[0] == Command {
		parent := os.Getppid()
		exited, stop := events.ExitChan(parent)
		defer stop()
		watched, cancel := whileParent(ctx, exited)
		defer cancel()
		if os.Getppid() != parent { // the parent left before its watch began
			cancel()
		}
		return answer(stdout, request(watched, stdin)), true
	}
	rest, devices := takeDevices(argv)
	if len(devices) < 2 {
		return 0, false
	}
	tokens, jsonMode := words(rest, argparse.JSONOutput(stdoutTTY, getenv("FROSTLINE_OUTPUT")))
	if len(tokens) == 0 || tokens[0] != "run" {
		return 0, false
	}
	if len(devices) > MaxDevices {
		return refuse(stdout, jsonMode, fmt.Sprintf("run takes at most %d devices", MaxDevices)), true
	}
	if err := distinct(devices); err != nil {
		return refuse(stdout, jsonMode, "run takes "+err.Error()), true
	}
	self, err := os.Executable()
	if err != nil {
		return refuse(stdout, jsonMode, "run cannot find the frostline front: "+err.Error()), true
	}
	stopped, stop := signal.NotifyContext(ctx, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP) // the children end with the front
	defer stop()
	result := Fan(stopped, devices, rest, Exec(self, os.Environ(), grace))
	if jsonMode {
		return answer(stdout, result), true
	}
	for i := range result.Devices {
		row := &result.Devices[i]
		if row.OK {
			_, _ = fmt.Fprintf(stdout, "%s: ok\n", row.Device)
		} else {
			_, _ = fmt.Fprintf(stdout, "%s: %s: %s\n", row.Device, row.Error, row.Message)
		}
		if out := strings.TrimRight(row.Stdout, "\n"); strings.TrimSpace(out) != "" {
			_, _ = fmt.Fprintln(stdout, "  "+strings.ReplaceAll(out, "\n", "\n  "))
		}
	}
	return exitCode(&result), true
}

// request runs fl.each for the broker's request on stdin, or answers why it is refused.
func request(ctx context.Context, stdin io.Reader) any {
	raw, err := io.ReadAll(io.LimitReader(stdin, requestMax+1))
	var req Request
	switch {
	case err != nil:
		return usage("fl.each could not read its request: " + err.Error())
	case len(raw) > requestMax:
		return usage("fl.each's request is over 256 KiB")
	}
	if req, err = decode(raw); err != nil {
		return usage("fl.each's request " + err.Error())
	}
	if err = req.Check(); err != nil {
		return usage(err.Error())
	}
	self, err := os.Executable()
	if err != nil {
		return usage("fl.each cannot find the frostline front: " + err.Error())
	}
	return Each(ctx, &req, Exec(self, os.Environ(), grace))
}

// requestKeys are Request's JSON names exactly. encoding/json matches a key to a field ignoring case and Unicode folding
// (`timeout_ſ` sets TimeoutS) and keeps the last match, so any other key is refused before the decode: the budgets are the
// broker's to set, never a script's (REVIEW-2110 F1).
var requestKeys = []string{"args", "source", "nonce", "timeout", "devices", "lent", "timeout_s", "calls_each", "check", "begun"}

// decode reads the broker's request: one JSON object whose keys are all exactly Request's.
func decode(raw []byte) (Request, error) {
	var req Request
	var keys map[string]json.RawMessage
	if json.Unmarshal(raw, &keys) != nil || keys == nil {
		return req, errors.New("is not one JSON object")
	}
	for key := range keys {
		if !slices.Contains(requestKeys, key) {
			return req, fmt.Errorf("has a key fl.each does not take: %q", key)
		}
	}
	if json.Unmarshal(raw, &req) != nil {
		return req, errors.New("has a field of the wrong type")
	}
	return req, nil
}

// whileParent is ctx until EXITED closes: the run that started `_each` is gone. A parent run killed outright (SIGKILL: no
// cleanup runs) leaves `_each` to init; ending ctx then kills each child run's launcher (exec.CommandContext), so no child
// drives on with a lent lock whose holder is dead (REVIEW-2110 F2b).
func whileParent(ctx context.Context, exited <-chan struct{}) (context.Context, context.CancelFunc) {
	ctx, cancel := context.WithCancel(ctx)
	go func() {
		select {
		case <-ctx.Done():
		case <-exited:
			cancel()
		}
	}()
	return ctx, cancel
}

// refusal is a request or a run refused as a whole.
type refusal struct {
	Error   string `json:"error"`
	Message string `json:"message"`
	OK      bool   `json:"ok"`
}

func usage(message string) refusal { return refusal{Error: "usage", Message: message} }

func refuse(stdout io.Writer, jsonMode bool, message string) int {
	if jsonMode {
		return answer(stdout, usage(message))
	}
	_, _ = fmt.Fprintln(stdout, "frostline: "+message)
	return 2
}

// answer writes reply as one JSON line: 0 when every device succeeded, 1 when one did not, 2 for a refusal.
func answer(stdout io.Writer, reply any) int {
	if err := json.NewEncoder(stdout).Encode(reply); err != nil {
		return 1
	}
	switch reply := reply.(type) {
	case Result:
		return exitCode(&reply)
	case refusal:
		return 2
	default:
		return 1
	}
}

func exitCode(result *Result) int {
	if result.OK {
		return 0
	}
	return 1
}

// takeDevices removes every --device from argv (up to `--`) and names them in order.
func takeDevices(argv []string) ([]string, []string) {
	rest := make([]string, 0, len(argv))
	var devices []string
	for i := 0; i < len(argv); i++ {
		token := argv[i]
		switch {
		case token == "--":
			return append(rest, argv[i:]...), devices
		case token == "--device" && i+1 < len(argv):
			i++
			devices = append(devices, argv[i])
		case strings.HasPrefix(token, "--device="):
			devices = append(devices, strings.TrimPrefix(token, "--device="))
		default:
			rest = append(rest, token)
		}
	}
	return rest, devices
}

// words are argv's words without the front's output flags, and whether one asked for JSON (the front's callerTokens).
func words(argv []string, jsonMode bool) ([]string, bool) {
	tokens := make([]string, 0, len(argv))
	for _, token := range argv {
		switch token {
		case "--json":
			jsonMode = true
		case "--verbose", "-v", "--quiet", "-q":
		default:
			tokens = append(tokens, token)
		}
	}
	return tokens, jsonMode
}
