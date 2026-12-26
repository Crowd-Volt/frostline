package hostfacts_test

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/ports"
)

const targetApp = "Target.app/Target"

// What an app feels goes to the app under test, everything else to the app the phone was started with (the test's runner).
func TestUnderAUITestTheAppUnderTestFeels(t *testing.T) {
	mailbox, folder := newMailbox(t)
	pid := os.Getpid()
	announce(t, folder, pid, "/private/var/containers/Bundle/x/"+targetApp)
	defer observer(t, folder, "frostline-text-cmd-", func(verb, _ string) string {
		return fmt.Sprintf(`{"status":"ok","by":"the runner","verb":%q}`, verb)
	})()
	defer observer(t, folder, fmt.Sprintf("frostline-hosted-%d-text-cmd-", pid), func(verb, argument string) string {
		return fmt.Sprintf(`{"status":"ok","by":"the app","verb":%q,"argument":%q}`, verb, argument)
	})()
	for _, c := range []struct{ target, verb, by string }{
		{targetApp, "sensor-motion", "the app"},
		{targetApp, "sensor-camera", "the app"},
		{targetApp, "shake", "the app"},
		{targetApp, "pasteboard-read", "the runner"},
		{"", "sensor-motion", "the runner"}, // no UI test: the app itself
	} {
		reply, err := hostfacts.AskApp(context.Background(), mailbox, c.target, c.verb, "rest", 30*time.Second, false)
		want := fmt.Sprintf(`{"status":"ok","by":%q,"verb":%q}`, c.by, c.verb)
		if c.by == "the app" {
			want = fmt.Sprintf(`{"status":"ok","by":%q,"verb":%q,"argument":"rest"}`, c.by, c.verb)
		}
		if err != nil || string(reply) != want {
			t.Errorf("%s with the app under test %q: %s %v, want %s", c.verb, c.target, reply, err, want)
		}
	}
}

// The runner never answers for an app under test that is not there: another process, or one that ended.
func TestNoAppUnderTestIsSaid(t *testing.T) {
	mailbox, folder := newMailbox(t)
	announce(t, folder, os.Getpid(), "/Applications/SafariViewService.app/SafariViewService")
	announce(t, folder, 2147483646, "/x/"+targetApp) // it ended
	defer observer(t, folder, "frostline-text-cmd-", func(string, string) string {
		t.Error("the runner was asked")
		return `{"status":"ok"}`
	})()
	_, err := hostfacts.AskApp(context.Background(), mailbox, targetApp, "shake", "", time.Second, false)
	var read *ports.ReadError
	if !errors.As(err, &read) || read.Kind != ports.ReadNoTarget {
		t.Fatalf("want ReadNoTarget, got %v", err)
	}
}

// A test ends its app and starts it again: the last one started is asked, by its number and not by the order of the names, and never
// another app whose name ends the same.
func TestTheAppUnderTestThatStartedLastIsAsked(t *testing.T) {
	mailbox, folder := newMailbox(t)
	mailbox.Alive = func(int) bool { return true }
	for _, pid := range []int{150, 200, 30} {
		announce(t, folder, pid, "/x/"+targetApp)
	}
	announce(t, folder, 900, "/x/My"+targetApp)
	defer observer(t, folder, "frostline-hosted-200-text-cmd-", func(string, string) string { return `{"status":"ok"}` })()
	if _, err := hostfacts.AskApp(context.Background(), mailbox, targetApp, "shake", "", 10*time.Second, false); err != nil {
		t.Fatal(err)
	}
}

func TestAnAppUnderTestThatDoesNotAnswerIsAStall(t *testing.T) {
	mailbox, folder := newMailbox(t)
	announce(t, folder, os.Getpid(), "/x/"+targetApp)
	_, err := hostfacts.AskApp(context.Background(), mailbox, targetApp, "shake", "", 40*time.Millisecond, false)
	var read *ports.ReadError
	if !errors.As(err, &read) || read.Kind != ports.ReadStalled || read.State != "queued" || read.WaitedMS != 40 {
		t.Fatalf("want a stall after 40 ms, got %#v (%v)", read, err)
	}
}

func announce(t *testing.T, folder string, pid int, path string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(folder, fmt.Sprintf("frostline-hosted-%d.ready", pid)), []byte(path), 0o600); err != nil {
		t.Fatal(err)
	}
}
