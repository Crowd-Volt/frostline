package main

import (
	"os"
	"testing"
)

// TestMain gives the tests an empty home, so a developer's saved contexts (~/.config/frostline) never turn a local test
// into a remote call.
func TestMain(m *testing.M) {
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
