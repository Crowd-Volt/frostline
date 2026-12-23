package main

import (
	"fmt"
	"os"
	"os/signal"
	"strings"
	"testing"
	"time"

	"frostline/codemode/brokercmd"
)

// TestMain gives the tests an empty home, so a developer's saved contexts (~/.config/frostline) never turn a local test
// into a remote call.
func TestMain(m *testing.M) {
	if len(os.Args) > 1 && os.Args[1] == brokercmd.JailCommand {
		// The type checker of an MCP server under test, on a machine with a kit: it never answers, and the server may not wait for it.
		time.Sleep(time.Minute)
		os.Exit(1)
	}
	if core := os.Getenv(testFrontCore); core != "" {
		os.Exit(testPipeFront(core))
	}
	if core := os.Getenv(testRecordFront); core != "" {
		os.Exit(testRecord(core, os.Args[1], os.Args[2]))
	}
	if os.Getenv("FROSTLINE_TEST_COMPARE_FRONT") == "1" {
		// The test binary stands in for the front that a compare calls: it answers with its own arguments and exits 3.
		fmt.Printf("progress\n{\"ok\": true, \"message\": %q, \"error\": %q}\n", strings.Join(os.Args[1:], " "), os.Getenv("FROSTLINE_OUTPUT"))
		os.Exit(3)
	}
	if mark := os.Getenv("FROSTLINE_TEST_COMPARE_SIGINT"); mark != "" {
		// A call that needs its interrupt: it says it is ready, then answers only if it is interrupted (a kill leaves no answer).
		stop := make(chan os.Signal, 1)
		signal.Notify(stop, os.Interrupt)
		_ = os.WriteFile(mark, []byte("ready"), 0o600)
		<-stop
		fmt.Println(`{"ok": false, "message": "interrupted"}`)
		os.Exit(130)
	}
	home, err := os.MkdirTemp("", "frostline-home-")
	if err != nil {
		panic(err)
	}
	_ = os.Setenv("HOME", home)
	_ = os.Unsetenv("XDG_CONFIG_HOME")
	_ = os.Unsetenv("FROSTLINE_CONFIG")
	code := m.Run()
	_ = os.RemoveAll(home)
	os.Exit(code)
}
