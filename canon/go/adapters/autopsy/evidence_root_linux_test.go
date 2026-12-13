package autopsy_test

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/autopsy"
	"frostline/ports"
)

// A live session's record names its frames and app run folders, which autopsy reads as roots. The device can replace folders
// between them and the state folder (its prefix, its frames folder, the device folder above the prefix) with links to another
// device's. None of these may lead the read to another device's files; the device's own folder is still read.

const (
	ownEvidence   = "owndevice4726"
	otherEvidence = "otherdevice4725"
)

type evidenceLayout struct{ state, runs, run, own, other string }

func writeEvidence(t *testing.T, path, body string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

func newEvidenceLayout(t *testing.T) evidenceLayout {
	t.Helper()
	l := evidenceLayout{state: t.TempDir()}
	l.runs = filepath.Join(l.state, "runs")
	l.run = filepath.Join(l.runs, "r1")
	l.own = filepath.Join(l.state, "dn-0000000a", "p")
	l.other = filepath.Join(l.state, "dn-0000000b", "p")
	writeEvidence(t, filepath.Join(l.run, "stderr.log"), "app started\n")
	writeEvidence(t, filepath.Join(l.own, "frames", "x.stderr"), "syscall 1006 ENOSYS "+ownEvidence+"\n")
	writeEvidence(t, filepath.Join(l.other, "frames", "lsd.stderr"), "syscall 1005 ENOSYS "+otherEvidence+"\n")
	return l
}

// analyzeSession runs the engine for the live session whose record names KEYS, with STATE as the request names it.
func analyzeSession(t *testing.T, l *evidenceLayout, state string, keys map[string]string) string {
	t.Helper()
	rec := map[string]string{"id": "s1", "run": l.run}
	for k, v := range keys {
		rec[k] = v
	}
	active, err := json.Marshal(rec)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	done := make(chan string, 1)
	go func() {
		e := &autopsy.Engine{Now: time.Now, Seconds: 10}
		answer, err := e.Analyze(ctx, &ports.AutopsyRequest{RunDir: l.run, State: state, Runs: l.runs, Active: active})
		if err != nil || answer.Error != "" {
			done <- "ERR " + answer.Error + " " + answer.Message
			return
		}
		done <- string(answer.Result)
	}()
	select {
	case got := <-done:
		return got
	case <-time.After(15 * time.Second):
		t.Fatal("autopsy blocked")
	}
	return ""
}

func replaceWithLink(t *testing.T, dir, target string) {
	t.Helper()
	if err := os.Rename(dir, dir+".real"); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, dir); err != nil {
		t.Fatal(err)
	}
}

func TestEvidenceRootRefusesALinkedDeviceFolder(t *testing.T) {
	l := newEvidenceLayout(t)
	replaceWithLink(t, filepath.Join(l.state, "dn-0000000a"), filepath.Join(l.state, "dn-0000000b"))
	if got := analyzeSession(t, &l, l.state, map[string]string{"frames": filepath.Join(l.own, "frames")}); strings.Contains(got, otherEvidence) {
		t.Fatalf("read another device's frames through a linked device folder: %.600s", got)
	}
}

func TestEvidenceRootRefusesAnAppRunBehindALinkedPrefix(t *testing.T) {
	l := newEvidenceLayout(t)
	replaceWithLink(t, l.own, l.other)
	if got := analyzeSession(t, &l, l.state, map[string]string{"app_run": filepath.Join(l.own, "frames")}); strings.Contains(got, otherEvidence) {
		t.Fatalf("read another device's folder as the app run: %.600s", got)
	}
}

// The record never names the state folder itself as evidence: that would walk every device's folder.
func TestEvidenceRootRefusesTheStateFolderItself(t *testing.T) {
	l := newEvidenceLayout(t)
	for _, frames := range []string{l.state, l.state + "/"} {
		if got := analyzeSession(t, &l, l.state, map[string]string{"frames": frames}); strings.Contains(got, otherEvidence) {
			t.Fatalf("frames=%q walked the state folder: %.600s", frames, got)
		}
	}
}

// The box names its state folder through a link: a plain prefix below it is read, a replaced one is not.
func TestEvidenceRootWithTheStateFolderNamedThroughALink(t *testing.T) {
	l := newEvidenceLayout(t)
	link := filepath.Join(t.TempDir(), "statelink")
	if err := os.Symlink(l.state, link); err != nil {
		t.Fatal(err)
	}
	keys := map[string]string{"frames": filepath.Join(link, "dn-0000000a", "p", "frames")}
	if got := analyzeSession(t, &l, link, keys); !strings.Contains(got, ownEvidence) {
		t.Fatalf("the device's own frames were not read: %.600s", got)
	}
	replaceWithLink(t, l.own, l.other)
	if got := analyzeSession(t, &l, link, keys); strings.Contains(got, otherEvidence) {
		t.Fatalf("read another device's frames through a linked prefix: %.600s", got)
	}
}

// A swap after the check: the folder and a link to another device's flip atomically (RENAME_EXCHANGE) while autopsies run.
func TestEvidenceRootRefusesASwapDuringTheRead(t *testing.T) {
	for name, pick := range map[string]func(evidenceLayout) (string, string){
		"prefix": func(l evidenceLayout) (string, string) { return l.own, l.other },
		"frames": func(l evidenceLayout) (string, string) {
			return filepath.Join(l.own, "frames"), filepath.Join(l.other, "frames")
		},
		"device-folder": func(l evidenceLayout) (string, string) { return filepath.Dir(l.own), filepath.Dir(l.other) },
	} {
		t.Run(name, func(t *testing.T) {
			l := newEvidenceLayout(t)
			dir, target := pick(l)
			alt := dir + ".alt"
			if err := os.Symlink(target, alt); err != nil {
				t.Fatal(err)
			}
			var stop atomic.Bool
			flipped := make(chan struct{})
			go func() {
				defer close(flipped)
				for !stop.Load() {
					_ = unix.Renameat2(unix.AT_FDCWD, dir, unix.AT_FDCWD, alt, unix.RENAME_EXCHANGE)
				}
			}()
			defer func() { stop.Store(true); <-flipped }()
			for deadline := time.Now().Add(3 * time.Second); time.Now().Before(deadline); {
				if got := analyzeSession(t, &l, l.state, map[string]string{"frames": filepath.Join(l.own, "frames")}); strings.Contains(got, otherEvidence) {
					t.Fatalf("read another device's frames during a swap: %.600s", got)
				}
			}
		})
	}
}

// The run folder's run/launch.stdout names the launch's controller folder, and the device can write it: a line naming another
// run's controller is not followed. The controller read is the one the session record's own launch unit names.
func TestControllerComesFromTheSessionsOwnUnit(t *testing.T) {
	l := newEvidenceLayout(t)
	own := filepath.Join(l.state, "controller-runs", "app-h85-I-20261210T120000Z-00a1b1")
	other := filepath.Join(l.state, "controller-runs", "app-h85-I-20261210T120000Z-00a1b2")
	writeEvidence(t, filepath.Join(own, "app.stderr"), "syscall 1011 ENOSYS owncontroller4731\n")
	writeEvidence(t, filepath.Join(other, "app.stderr"), "syscall 1012 ENOSYS othercontroller4732\n")
	stdout := filepath.Join(l.run, "run", "launch.stdout")
	for _, c := range []struct {
		name, names, unit, want, never string
	}{
		{"own", own, "ios-linux-app-h85-I-20261210T120000Z-00a1b1", "owncontroller4731", "othercontroller4732"},
		{"forged", other, "ios-linux-app-h85-I-20261210T120000Z-00a1b1", "", "othercontroller4732"},
		{"no-unit", other, "", "", "othercontroller4732"},
	} {
		t.Run(c.name, func(t *testing.T) {
			writeEvidence(t, stdout, `{"installed": true, "controller": "`+c.names+`"}`+"\n")
			got := analyzeSession(t, &l, l.state, map[string]string{"unit": c.unit})
			if strings.Contains(got, c.never) {
				t.Fatalf("read the controller run/launch.stdout named: %.600s", got)
			}
			if c.want != "" && !strings.Contains(got, c.want) {
				t.Fatalf("the session's own controller was not read: %.600s", got)
			}
		})
	}
}
