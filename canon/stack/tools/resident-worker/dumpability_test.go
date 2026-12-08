package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"testing"
)

func TestResidentInitDeniesSameUIDProcRoot(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root may bypass proc-root restrictions with CAP_SYS_PTRACE")
	}
	const child = "FROSTLINE_TEST_RESIDENT_PROTECTED"
	if os.Getenv(child) == "1" {
		os.Args = []string{os.Args[0], "ctrl-serve"}
		main()
		return
	}
	f := newFixture(t)
	record := filepath.Join(f.state, "record.json")
	body, err := json.Marshal(map[string]any{
		"state": f.state, "socket_root": f.state, "key": f.key, "session_key": f.session, "core_socket": f.sock,
		"sid": "test", "t_up": 1.5, "frames": f.frames, "screen_w": 402, "screen_h": 874,
		"app_scale": 3, "text_timeout_s": f.textWait,
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(record, body, 0o600); err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestResidentInitDeniesSameUIDProcRoot$")
	cmd.Stderr = os.Stderr
	cmd.Env = append(os.Environ(), child+"=1")
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	stdin, err := cmd.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() {
		_ = stdin.Close()
		_ = cmd.Wait()
	}()
	if _, err := fmt.Fprintln(stdin, record); err != nil {
		t.Fatal(err)
	}
	if ready, err := bufio.NewReader(stdout).ReadString('\n'); err != nil || ready != "ready\n" {
		t.Fatalf("resident failed to initialize: %q %v", ready, err)
	}
	path := fmt.Sprintf("/proc/%d/root", cmd.Process.Pid)
	_, err = os.Readlink(path)
	if !errors.Is(err, syscall.EACCES) {
		t.Fatalf("same-UID peer could read resident root: %v", err)
	}
}
