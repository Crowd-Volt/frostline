package main

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/legacy"
	"frostline/api/wire"
	"frostline/service"
)

func TestFlowEnvUsesPrivateStdinAndPreservesLegacyValues(t *testing.T) {
	t.Parallel()
	home, err := filepath.Abs("../../../stack")
	if err != nil {
		t.Fatal(err)
	}
	state := t.TempDir()
	wrapper := filepath.Join(state, "wrapper")
	script := `#!/usr/bin/python3
import os
import sys
from pathlib import Path

assert sys.argv[1:3] == ["flow", "--env-file=-"]
assert "café" not in repr(sys.argv) and "café" not in repr(dict(os.environ))
assert Path(os.environ["FROSTLINE_CORE_IO_DIR"], "plan.yaml").read_text() == "fixture"
sys.path.insert(0, str(Path(os.environ["FROSTLINE_HOME"]) / "tools"))
from frostline_core import flow_env_file

assert flow_env_file("-") == {"LOWER_key": "  café \"quo'te\"  ", "EMPTY": ""}
print("ok")
`
	must(t, writeExec(wrapper, []byte(script), 0o600))
	must(t, os.Chmod(wrapper, 0o700)) //nolint:gosec // executable fixture in private directory
	source := filepath.Join(state, "caller.yaml")
	must(t, os.WriteFile(source, []byte("fixture"), 0o600))
	input, err := os.Open(source) //nolint:gosec // private test fixture
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = input.Close() }()
	b := legacyBridge{procRoot: hostProcFixture(t), r: &legacy.Runner{Wrapper: wrapper, Home: home, State: state}, archives: archiveBudget{
		probe: func(string) (archiveUsage, uint64, error) {
			return archiveUsage{bytes: 64 << 30, inodes: 1_000_000}, 4096, nil
		},
	}}
	args, err := service.SchemaDecoder(catalog(), "flow")([]byte(`{"file":"/caller/steps.yaml","dry_run":true}`))
	must(t, err)
	var output, stderr bytes.Buffer
	c := &service.Request{Verb: "flow", Args: args, InputFile: input, FlowEnv: map[string]string{
		"LOWER_key": "  café \"quo'te\"  ", "EMPTY": "",
	}, Stdout: &output, Stderr: &stderr}
	if result := b.Run(t.Context(), c); result.Code != 0 || strings.TrimSpace(output.String()) != "ok" {
		t.Fatalf("typed environment did not reach the Python reader: code=%d error=%s", result.Code, stderr.String())
	}
	c.InputFile = nil
	stderr.Reset()
	if result := b.Run(t.Context(), c); result.Code == 0 || result.Started || !strings.Contains(stderr.String(), errArchiveInput.Error()) {
		t.Fatalf("missing plan descriptor reached staging: %+v", result)
	}
	c.InputFile = input
	c.Stdout, c.Stderr = io.Discard, io.Discard
	c.Stdin = strings.NewReader("other input")
	if result := b.Run(t.Context(), c); result.Code == 0 || result.Started {
		t.Fatalf("mixed stdin reached Python: %+v", result)
	}
	c.Stdin = nil
	c.Args, err = service.SchemaDecoder(catalog(), "flow")([]byte(`{"file":"/caller/steps.yaml","dry_run":true,"env_file":["/host-secret"]}`))
	must(t, err)
	if result := b.Run(t.Context(), c); result.Code == 0 || result.Started {
		t.Fatalf("mixed raw env files reached Python: %+v", result)
	}
	c.Args = args
	must(t, os.Truncate(source, maxFlowPlanBytes+1))
	if result := b.Run(t.Context(), c); result.Code == 0 || result.Started {
		t.Fatalf("oversized plan reached Python: %+v", result)
	}
}

func TestFlowEnvRefusesRawPathsAndInvalidSecretShapesBeforeSpawning(t *testing.T) {
	t.Parallel()
	const secret = "sensitive-fixture-value"
	defaultArgs := []byte(`{"file":"/caller/steps.yaml","dry_run":true}`)
	flow, err := service.SchemaDecoder(catalog(), "flow")(defaultArgs)
	must(t, err)
	rawFile, err := service.SchemaDecoder(catalog(), "flow")([]byte(`{"file":"/caller/steps.yaml","dry_run":true,"env_file":["/sensitive-fixture-value"]}`))
	must(t, err)
	rawEnv, err := service.SchemaDecoder(catalog(), "flow")([]byte(`{"file":"/caller/steps.yaml","dry_run":true,"env":["KEY=sensitive-fixture-value"]}`))
	must(t, err)
	notPlan, err := service.SchemaDecoder(catalog(), "flow")([]byte(`{"file":"/caller/steps.yaml"}`))
	must(t, err)
	look, err := service.SchemaDecoder(catalog(), "look")([]byte("{}"))
	must(t, err)
	state := t.TempDir()
	source := filepath.Join(state, "plan.yaml")
	must(t, os.WriteFile(source, []byte("fixture"), 0o600))
	input, err := os.Open(source) //nolint:gosec // private test fixture
	must(t, err)
	defer func() { _ = input.Close() }()
	b := legacyBridge{r: &legacy.Runner{Wrapper: "/bin/true", State: state}, archives: archiveBudget{
		probe: func(string) (archiveUsage, uint64, error) {
			return archiveUsage{bytes: 64 << 30, inodes: 1_000_000}, 4096, nil
		},
	}}
	for _, tc := range []struct {
		args   service.Args
		values map[string]string
		verb   wire.VerbName
	}{
		{rawFile, nil, "flow"},
		{rawEnv, nil, "flow"},
		{notPlan, nil, "flow"},
		{look, map[string]string{"X": secret}, "look"},
		{flow, map[string]string{"X": secret + "\rBAD=1"}, "flow"},
	} {
		var stderr bytes.Buffer
		result := b.Run(t.Context(), &service.Request{Verb: tc.verb, Args: tc.args, InputFile: input, FlowEnv: tc.values, Stderr: &stderr, Stdout: io.Discard})
		if result.Code == 0 || result.Started || strings.Contains(stderr.String(), secret) {
			t.Fatalf("unsafe flow request: exit=%d started=%t", result.Code, result.Started)
		}
	}
}

func TestSocketFlowEnvPreservesTypedSecretsAndDefaultAdmission(t *testing.T) {
	t.Parallel()
	const secret = "sensitive-fixture-value"
	c := call("flow", "d0", `{"file":"/caller/steps.yaml","dry_run":true}`, nil)
	c.FlowEnv = map[string]string{"NAME": secret}
	refused := newBox(t, false, time.Second)
	got := roundTrip(t, refused.sock, c)
	if got.accepted || got.exit == nil || got.exit.Code == 0 || strings.Contains(got.errText+got.out, secret) {
		t.Fatal("unavailable flow accepted or disclosed its secret")
	}
	received := make(chan map[string]string, 1)
	allowed := newBoxWith(t, false, time.Second, map[string]service.Handler{
		"flow": func(_ context.Context, req *service.Request) (service.Reply, error) {
			received <- req.FlowEnv
			return service.Reply{}, nil
		},
	})
	got = roundTrip(t, allowed.sock, c)
	if !got.accepted || got.exit == nil || got.exit.Code != 0 {
		t.Fatal("test flow handler did not finish")
	}
	select {
	case got := <-received:
		if !maps.Equal(got, c.FlowEnv) {
			t.Fatal("typed flow secrets were lost in dispatch")
		}
	default:
		t.Fatal("flow handler was not called")
	}
}

func TestLaunchSecretsUsePrivateStdin(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	wrapper := filepath.Join(state, "wrapper")
	must(t, writeExec(wrapper, []byte(`#!/usr/bin/python3
import json
import os
import sys
from pathlib import Path

assert sys.argv[1:3] == ["up", "--secrets=-"]
assert "never-log-me" not in repr(sys.argv) + repr(dict(os.environ))
for pid in (os.getpid(), os.getppid()):
    for name in ("cmdline", "environ"):
        assert b"never-log-me" not in (Path("/proc") / str(pid) / name).read_bytes()
assert json.load(sys.stdin) == {"fixture.password": "never-log-me\nsecond line"}
print("ok")
`), 0o600))
	must(t, os.Chmod(wrapper, 0o700)) //nolint:gosec // private test wrapper
	bridge := legacyBridge{r: &legacy.Runner{Wrapper: wrapper, State: state}}
	args, err := service.SchemaDecoder(catalog(), "up")([]byte(`{"target":"Demo","app_arg":[{"secret":"fixture.password"}]}`))
	must(t, err)
	var output, stderr bytes.Buffer
	call := &service.Request{Verb: "up", Args: args, Stdout: &output, Stderr: &stderr,
		LaunchSecrets: map[string]string{"fixture.password": "never-log-me\nsecond line"}}
	if result := bridge.Run(t.Context(), call); result.Code != 0 || strings.TrimSpace(output.String()) != "ok" {
		t.Fatalf("launch did not receive private stdin: code=%d error=%s", result.Code, stderr.String())
	}
	if strings.Contains(output.String()+stderr.String(), "never-log-me") {
		t.Fatal("launch exposed a secret in subprocess output")
	}
	for _, values := range []map[string]string{
		{"wrong.name": "value"},
		{"fixture.password": "bad\x00value"},
	} {
		call.LaunchSecrets = values
		if result := bridge.Run(t.Context(), call); result.Code == 0 || result.Started {
			t.Fatal("launch accepted invalid or mismatched bridge values")
		}
	}
	call.LaunchSecrets = map[string]string{"fixture.password": "valid"}

	call.Stdin = strings.NewReader("raw input")
	if result := bridge.Run(t.Context(), call); result.Code == 0 || result.Started {
		t.Fatal("launch accepted raw stdin alongside typed secrets")
	}
}

func TestSocketLaunchSecretsAdmission(t *testing.T) {
	t.Parallel()
	const ref = `{"secret_env":["TOKEN=key"]}`
	received := make(chan map[string]string, 8)
	handlers := map[string]service.Handler{"up": func(_ context.Context, c *service.Request) (service.Reply, error) {
		received <- c.LaunchSecrets
		return service.Reply{}, nil
	}}
	b := newBoxWith(t, false, time.Second, handlers)
	for name, tc := range map[string]struct {
		values map[string]string
		args   string
	}{
		"raw path":        {args: `{"secrets":"/private/launch.json"}`},
		"raw stdin":       {args: `{"secrets":"-"}`},
		"missing":         {args: ref},
		"extra":           {args: ref, values: map[string]string{"key": "value", "extra": "value"}},
		"mismatched":      {args: ref, values: map[string]string{"other": "value"}},
		"tab":             {args: ref, values: map[string]string{"key": "tab\tvalue"}},
		"newline":         {args: ref, values: map[string]string{"key": "line\nvalue"}},
		"carriage return": {args: ref, values: map[string]string{"key": "line\rvalue"}},
	} {
		t.Run(name, func(t *testing.T) {
			c := call("up", "", tc.args, nil)
			c.LaunchSecrets = tc.values
			r := roundTrip(t, b.sock, c)
			if r.accepted || r.exit == nil || r.exit.Code != 2 {
				t.Fatalf("invalid launch reached admission: %+v", r)
			}
		})
	}
	many := make(map[string]string)
	var refs []string
	for i := range 129 {
		name := fmt.Sprintf("K%d", i)
		refs = append(refs, name+"="+name)
		many[name] = "value"
	}
	largeArgs, err := json.Marshal(map[string][]string{"secret_env": refs})
	must(t, err)
	for _, tc := range []struct {
		values map[string]string
		args   string
	}{
		{values: map[string]string{"key": "nul\x00value"}, args: ref},
		{values: many, args: string(largeArgs)},
	} {
		// Bypass the client's encoder so the server validates the received frame.
		c := call("up", "", tc.args, nil)
		payload, encErr := wire.Encode(c)
		must(t, encErr)
		var fields map[string]json.RawMessage
		must(t, json.Unmarshal(payload, &fields))
		if fields == nil {
			t.Fatal("encoded call is not an object")
		}
		fields["launch_secrets"], encErr = json.Marshal(tc.values)
		must(t, encErr)
		payload, encErr = json.Marshal(fields)
		must(t, encErr)
		conn, dialErr := net.DialUnix("unix", nil, &net.UnixAddr{Name: b.sock, Net: "unix"})
		must(t, dialErr)
		w := wire.NewClientConn(conn)
		t.Cleanup(func() { _ = w.Close() })
		must(t, w.SetReadDeadline(time.Now().Add(5*time.Second)))
		_, writeErr := conn.Write(binary.BigEndian.AppendUint32(nil, uint32(len(payload)))) //nolint:gosec // small test frame
		must(t, writeErr)
		_, writeErr = conn.Write(payload)
		must(t, writeErr)
		if r := collect(t, w); r.accepted {
			t.Fatal("invalid raw frame was accepted")
		}
	}
	if len(received) != 0 {
		t.Fatal("invalid launch reached the handler")
	}
	valid := call("up", "", ref, nil)
	valid.LaunchSecrets = map[string]string{"key": "fixture"}
	if r := roundTrip(t, b.sock, valid); !r.accepted || r.exit == nil || r.exit.Code != 0 {
		t.Fatalf("valid launch was refused: %+v", r)
	}
	select {
	case got := <-received:
		if !maps.Equal(got, valid.LaunchSecrets) {
			t.Fatal("launch secret map was lost in dispatch")
		}
	default:
		t.Fatal("valid launch did not reach the handler")
	}
	if os.Geteuid() != 0 {
		team := newBoxWith(t, true, time.Second, handlers)
		c := call("up", "", `{"app_arg":[{"secret":"key"}]}`, nil)
		c.LaunchSecrets = valid.LaunchSecrets
		r := roundTrip(t, team.sock, c)
		if r.accepted || r.exit == nil || r.exit.Code != 2 || !strings.Contains(r.errText, "use --secret-env") {
			t.Fatalf("team secret argument not refused: %+v", r)
		}
	}
}

func TestLaunchSecretsStdinRevalidatesValues(t *testing.T) {
	t.Parallel()
	if _, err := launchSecretsStdin(map[string]string{"key": "invalid\x00value"}); err == nil {
		t.Fatal("private stdin encoder accepts a NUL value")
	}
}

// The payload is as large as the values the budget measured: HTML characters are not escaped six bytes each (REVIEW-1561-r1
// nit 4), and the Python reader still gets the same object back.
func TestLaunchSecretsStdinMatchesTheMeasuredBudget(t *testing.T) {
	t.Parallel()
	value := strings.Repeat("<>&", 1000)
	in, err := launchSecretsStdin(map[string]string{"key": value})
	if err != nil {
		t.Fatal(err)
	}
	body, err := io.ReadAll(in)
	if err != nil {
		t.Fatal(err)
	}
	if len(body) > len(value)+len(`{"key":""}`)+1 || strings.Contains(string(body), "\\u003c") {
		t.Fatalf("%d bytes for a %d-byte value", len(body), len(value))
	}
	var back map[string]string
	if err := json.Unmarshal(body, &back); err != nil || back["key"] != value {
		t.Fatalf("round trip: %v", err)
	}
}
