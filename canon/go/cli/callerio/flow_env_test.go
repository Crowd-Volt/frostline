package callerio_test

import (
	"encoding/json"
	"maps"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/cli/callerio"
	"frostline/schema"
)

func TestFlowEnvMergesFilesAndExplicitOverrides(t *testing.T) {
	home := t.TempDir()
	path := filepath.Join(home, "flow.env")
	data := []byte("# caller-only secrets\r\nTOKEN=' old value '\nUNICODE=\"café\"\u2028EXTRA=first\n")
	if err := os.WriteFile(path, data, 0o600); err != nil {
		t.Fatal(err)
	}
	args := schema.RawArgs{
		"env_file": json.RawMessage(`["~/flow.env","-"]`),
		"env":      json.RawMessage(`["TOKEN=older","TOKEN=  \"explicit=value\"  ","EMPTY="]`),
	}
	flow, err := callerio.FlowEnv(t.Context(), args, home, strings.NewReader("TOKEN=\"  newer 'value'  \"\n"))
	if err != nil {
		t.Fatal(err)
	}
	if flow["TOKEN"] != "  \"explicit=value\"  " || flow["UNICODE"] != "café" || flow["EXTRA"] != "first" || flow["EMPTY"] != "" {
		t.Fatal("env file values did not round-trip in input order")
	}
	if len(args) != 0 {
		t.Fatal("env arguments remain in the outgoing argument map")
	}
}

func TestFlowEnvErrorsDoNotPrintValues(t *testing.T) {
	for _, input := range []string{"INVALID SECRET", "KEY=SECRET\x00", "KEY=" + strings.Repeat("x", 1<<20)} {
		args := schema.RawArgs{"env_file": json.RawMessage(`["-"]`)}
		if _, err := callerio.FlowEnv(t.Context(), args, "", strings.NewReader(input)); err == nil || strings.Contains(err.Error(), "SECRET") {
			t.Fatal("expected a bounded, redacted env file error")
		}
		if _, exists := args["env_file"]; !exists {
			t.Fatal("failed parsing removed the original arguments")
		}
	}
}

func TestFlowEnvRefusesGroupReadableFile(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "flow.env")
	if err := os.WriteFile(path, []byte("TOKEN=SECRET\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	chmodErr := os.Chmod(path, 0o640) // #nosec G302 -- fixture exercises the privacy refusal.
	if chmodErr != nil {
		t.Fatal(chmodErr)
	}
	args := schema.RawArgs{"env_file": json.RawMessage(`["~/flow.env"]`)}
	if _, err := callerio.FlowEnv(t.Context(), args, dir, nil); err == nil || !strings.Contains(err.Error(), "readable only by you") {
		t.Fatalf("expected privacy refusal, got %v", err)
	}
}

func TestFlowEnvExplicitErrorsDoNotPrintValues(t *testing.T) {
	for _, input := range []string{`["bad key=SECRET"]`, `["SECRET"]`, `["KEY=SECRET\u2028"]`, `["KEY=SECRET\u0000"]`} {
		args := schema.RawArgs{"env": json.RawMessage(input)}
		if _, err := callerio.FlowEnv(t.Context(), args, "", nil); err == nil || strings.Contains(err.Error(), "SECRET") {
			t.Fatal("expected a redacted explicit env error")
		}
	}
}

func TestFlowEnvTakesMaestrosNamesFromTheShell(t *testing.T) {
	ctx := callerio.WithEnviron(t.Context(), []string{"MAESTRO_EXAMPLE=shell", "MAESTRO_USER=shell", "MAESTRO_EMPTY=", "MAESTRO_SHARD_ID=9",
		"MAESTRO_KEY=two\nlines", "HOME=/home/ada", "EXAMPLE=x"})
	flow, err := callerio.FlowEnv(ctx, schema.RawArgs{"env": json.RawMessage(`["MAESTRO_USER=call"]`)}, "", nil)
	if err != nil {
		t.Fatal(err)
	}
	if want := map[string]string{"MAESTRO_EXAMPLE": "shell", "MAESTRO_USER": "call"}; !maps.Equal(flow, want) {
		t.Fatalf("the flow gets %q, want %q", flow, want)
	}
}

func TestFlowEnvLeavesMaestrosOwnKeysInTheShell(t *testing.T) {
	ctx := callerio.WithEnviron(t.Context(), []string{"MAESTRO_CLOUD_API_KEY=shell", "MAESTRO_CLI_AI_KEY=shell", "MAESTRO_MY_KEY=shell"})
	for args, want := range map[string]map[string]string{
		`[]`:                          {"MAESTRO_MY_KEY": "shell"},
		`["MAESTRO_CLI_AI_KEY=call"]`: {"MAESTRO_MY_KEY": "shell", "MAESTRO_CLI_AI_KEY": "call"},
	} {
		flow, err := callerio.FlowEnv(ctx, schema.RawArgs{"env": json.RawMessage(args)}, "", nil)
		if err != nil {
			t.Fatal(err)
		}
		if !maps.Equal(flow, want) {
			t.Errorf("-e %s: the flow gets %q, want %q", args, flow, want)
		}
	}
}
