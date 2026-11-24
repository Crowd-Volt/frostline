package main

import (
	"bytes"
	"context"
	"io"
	"maps"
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
sys.path.insert(0, str(Path(os.environ["FROSTLINE_HOME"]) / "tools"))
from frostline_core import flow_env_file

assert flow_env_file("-") == {"LOWER_key": "  café \"quo'te\"  ", "EMPTY": ""}
print("ok")
`
	must(t, os.WriteFile(wrapper, []byte(script), 0o600))
	must(t, os.Chmod(wrapper, 0o700)) //nolint:gosec // executable fixture in private directory
	b := legacyBridge{r: &legacy.Runner{Wrapper: wrapper, Home: home, State: state}}
	args, err := service.SchemaDecoder(catalog(), "flow")([]byte(`{"file":"/caller/steps.yaml"}`))
	must(t, err)
	var output, stderr bytes.Buffer
	c := &service.Call{Verb: "flow", Args: args, FlowEnv: map[string]string{
		"LOWER_key": "  café \"quo'te\"  ", "EMPTY": "",
	}, Stdout: &output, Stderr: &stderr}
	if result := b.Run(t.Context(), c); result.Code != 0 || strings.TrimSpace(output.String()) != "ok" {
		t.Fatalf("typed environment did not reach the Python reader: code=%d error=%s", result.Code, stderr.String())
	}
	c.Stdout, c.Stderr = io.Discard, io.Discard
	c.Stdin = strings.NewReader("other input")
	if result := b.Run(t.Context(), c); result.Code == 0 || result.Started {
		t.Fatalf("mixed stdin reached Python: %+v", result)
	}
	c.Stdin = nil
	c.Args, err = service.SchemaDecoder(catalog(), "flow")([]byte(`{"file":"/caller/steps.yaml","env_file":["/host-secret"]}`))
	must(t, err)
	if result := b.Run(t.Context(), c); result.Code == 0 || result.Started {
		t.Fatalf("mixed raw env files reached Python: %+v", result)
	}
}

func TestFlowEnvRefusesRawPathsAndInvalidSecretShapesBeforeSpawning(t *testing.T) {
	const secret = "sensitive-fixture-value"
	defaultArgs := []byte(`{"file":"/caller/steps.yaml"}`)
	flow, err := service.SchemaDecoder(catalog(), "flow")(defaultArgs)
	must(t, err)
	rawFile, err := service.SchemaDecoder(catalog(), "flow")([]byte(`{"file":"/caller/steps.yaml","env_file":["/sensitive-fixture-value"]}`))
	must(t, err)
	rawEnv, err := service.SchemaDecoder(catalog(), "flow")([]byte(`{"file":"/caller/steps.yaml","env":["KEY=sensitive-fixture-value"]}`))
	must(t, err)
	look, err := service.SchemaDecoder(catalog(), "look")([]byte("{}"))
	must(t, err)
	b := legacyBridge{r: &legacy.Runner{Wrapper: "/bin/true"}}
	for _, tc := range []struct {
		args   service.Args
		values map[string]string
		verb   wire.VerbName
	}{
		{rawFile, nil, "flow"},
		{rawEnv, nil, "flow"},
		{look, map[string]string{"X": secret}, "look"},
		{flow, map[string]string{"X": secret + "\rBAD=1"}, "flow"},
	} {
		var stderr bytes.Buffer
		result := b.Run(t.Context(), &service.Call{Verb: tc.verb, Args: tc.args, FlowEnv: tc.values, Stderr: &stderr, Stdout: io.Discard})
		if result.Code == 0 || result.Started || strings.Contains(stderr.String(), secret) {
			t.Fatalf("unsafe flow request: exit=%d started=%t", result.Code, result.Started)
		}
	}
}

func TestSocketFlowEnvPreservesTypedSecretsAndDefaultAdmission(t *testing.T) {
	const secret = "sensitive-fixture-value"
	c := call("flow", "d0", `{"file":"/caller/steps.yaml","dry_run":true}`, nil)
	c.FlowEnv = map[string]string{"NAME": secret}
	refused := newBox(t, false, time.Second)
	reply := roundTrip(t, refused.sock, c)
	if reply.accepted || reply.exit == nil || reply.exit.Code == 0 || strings.Contains(reply.errText+reply.out, secret) {
		t.Fatal("unavailable flow accepted or disclosed its secret")
	}
	received := make(chan map[string]string, 1)
	allowed := newBoxWith(t, false, time.Second, map[string]service.Handler{
		"flow": func(_ context.Context, req *service.Call) service.Outcome {
			received <- req.FlowEnv
			return service.Outcome{}
		},
	})
	reply = roundTrip(t, allowed.sock, c)
	if !reply.accepted || reply.exit == nil || reply.exit.Code != 0 {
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
