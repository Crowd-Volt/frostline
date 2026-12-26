package local_test

import (
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/cli/local"
)

// A call that finds no core says why the core ended, whether nothing listens any more or systemd held the socket and closed it. A core that
// did not end with an error, and an update, keep their own words.
func TestACallSaysWhyTheCoreEnded(t *testing.T) {
	const why = "open state store: the disk is full"
	folders, n := t.TempDir(), 0 // a subtest's own has its name in it, too long for a socket's path
	for name, c := range map[string]struct {
		ended          func(context.Context) string
		want           string
		age            time.Duration // of the update's lock
		account        int           // whose client it is, 0: not said; the lock is this account's
		listen, update bool
	}{
		"cut, and it said why":                     {ended: func(context.Context) string { return why }, listen: true, want: why},
		"nobody listens, it said why":              {ended: func(context.Context) string { return why }, want: why},
		"cut, no error of the core":                {ended: func(context.Context) string { return "" }, listen: true, want: "call ended before exit"},
		"nobody listens, no error":                 {ended: func(context.Context) string { return "" }, want: "connect to Frostline core"},
		"cut, and nobody to ask":                   {listen: true, want: "call ended before exit"},
		"nobody listens, nobody to ask":            {want: "connect to Frostline core"},
		"an update cut it, that is told":           {ended: func(context.Context) string { return why }, listen: true, update: true, want: "an update of Frostline cut this command off"},
		"cut under another account's update":       {ended: func(context.Context) string { return why }, listen: true, update: true, account: os.Getuid() + 1, want: why},
		"cut, an install that ended left its lock": {ended: func(context.Context) string { return why }, listen: true, update: true, age: 3 * time.Minute, want: why},
	} {
		n++
		t.Run(name, func(t *testing.T) {
			folder := filepath.Join(folders, strconv.Itoa(n))
			if err := os.Mkdir(folder, 0o700); err != nil {
				t.Fatal(err)
			}
			socket, lock := filepath.Join(folder, "core.sock"), filepath.Join(folder, "core-switch.lock")
			if c.listen {
				listener, err := listenTestSocket(t.Context(), socket)
				if err != nil {
					t.Fatal(err)
				}
				defer func() { _ = listener.Close() }()
				go func() {
					if reached, acceptErr := listener.Accept(); acceptErr == nil {
						if c.update {
							_ = os.WriteFile(lock, nil, 0o600)                                   //nolint:errcheck // the assertion below notices
							_ = os.Chtimes(lock, time.Now().Add(-c.age), time.Now().Add(-c.age)) //nolint:errcheck // as above
						}
						_ = reached.Close()
					}
				}()
			}
			_, err := (&local.Client{Socket: socket, Switch: lock, Ended: c.ended, Account: c.account}).Call(t.Context(), tapCall(), nil, local.Streams{Stderr: io.Discard}, nil, nil)
			if err == nil || !strings.Contains(err.Error(), c.want) {
				t.Fatalf("err = %v, want %q", err, c.want)
			}
			var ended *local.EndedError
			if errors.As(err, &ended) != (c.want == why) {
				t.Fatalf("err = %#v", err)
			}
			if refusal := local.Refusal("look", err); (refusal != nil) != (c.want == why) || refusal != nil && (refusal.Message != ended.Error() || refusal.Said.Next != ended.Next()) {
				t.Errorf("refusal %+v of %v", refusal, err)
			}
			if ended != nil && (ended.Next() != "journalctl --user -u frostline-core.service -n 20" || errors.Unwrap(ended) == nil) {
				t.Errorf("next %q, cause %v", ended.Next(), errors.Unwrap(ended))
			}
		})
	}
}

// The person's own front asks.
func TestTheFrontAsksWhyTheCoreEnded(t *testing.T) {
	if front := local.DefaultClient(); front.Ended == nil || front.Failed == nil {
		t.Error("the front does not ask why the core ended")
	}
}
