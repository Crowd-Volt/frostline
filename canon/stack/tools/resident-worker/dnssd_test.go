package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// The daemon is told of new DNS servers once each, and of nothing else: not of the same text in a new file, not of a file that is gone.
func TestTheDaemonIsToldOfNewDNSServers(t *testing.T) {
	dir := t.TempDir()
	conf, told := filepath.Join(dir, "resolv.conf"), filepath.Join(dir, "told")
	put := func(text string) {
		if err := os.WriteFile(conf+".new", []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Rename(conf+".new", conf); err != nil {
			t.Fatal(err)
		}
	}
	put("nameserver 192.0.2.1\n")
	daemon := exec.Command("sh", "-c", `trap 'cat "$0" >> "$1"' HUP; echo up > "$1"; while :; do sleep 0.02; done`, conf, told) //nolint:gosec,noctx // a stand-in of the test's own
	if err := daemon.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = daemon.Process.Kill(); _ = daemon.Wait() }()
	said := func() string { b, _ := os.ReadFile(told); return string(b) }
	until := func(want string) {
		t.Helper()
		for end := time.Now().Add(10 * time.Second); said() != want; time.Sleep(10 * time.Millisecond) {
			if time.Now().After(end) {
				t.Fatalf("the daemon was told %q, not %q", said(), want)
			}
		}
	}
	until("up\n")
	go followResolver(daemon.Process.Pid, conf, 20*time.Millisecond)
	time.Sleep(100 * time.Millisecond)
	put("nameserver 192.0.2.2\n")
	until("up\nnameserver 192.0.2.2\n")
	put("nameserver 192.0.2.2\n") // a new file, nothing new in it
	time.Sleep(100 * time.Millisecond)
	if err := os.Remove(conf); err != nil {
		t.Fatal(err)
	}
	time.Sleep(100 * time.Millisecond)
	put("nameserver 192.0.2.3\n")
	until("up\nnameserver 192.0.2.2\nnameserver 192.0.2.3\n")
	if strings.Count(said(), "nameserver") != 2 {
		t.Fatal(said())
	}
}
