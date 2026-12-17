package main

import (
	"bytes"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"log/slog"
	"net"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/signedmanifest"
	"frostline/cli/callerio"
	"frostline/cli/local"
	"frostline/cli/remote"

	"context"

	"frostline/api/wire"
)

type kitFile struct{ *bytes.Reader }

func (kitFile) Close() error { return nil }

type oneBuildKit struct {
	key ed25519.PrivateKey
	bin []byte
}

// boxKey is a box core's signing key; seed picks which box.
func boxKey(seed byte) ed25519.PrivateKey {
	return ed25519.NewKeyFromSeed(bytes.Repeat([]byte{seed}, ed25519.SeedSize))
}

func boxCore(seed byte) string {
	pub, _ := boxKey(seed).Public().(ed25519.PublicKey)
	return signedmanifest.KeyFingerprint(pub)
}

func (k oneBuildKit) Manifest(context.Context) ([]byte, error) {
	return json.Marshal(signedmanifest.SignManifest(k.key, 5, map[string]string{"linux-arm64": https.Digest(sha256.Sum256(k.bin)).String()}))
}

func (oneBuildKit) Installer(*https.InstallInvite) ([]byte, error) { return []byte("#!/bin/sh\n"), nil }
func (k oneBuildKit) Open(https.Target) (io.ReadSeekCloser, error) {
	return kitFile{bytes.NewReader(k.bin)}, nil
}

var (
	laptopFront = []byte("front on the laptop")
	boxFront    = []byte("front the box's kit pins")
)

// aKitBox is a serve that pins boxFront for linux-arm64 and knows one token.
func aKitBox(t *testing.T) (url, pin string, want https.Digest) {
	t.Helper()
	return aKitBoxOf(t, 1, boxFront)
}

// aKitBoxOf is a box with core key seed that pins front.
func aKitBoxOf(t *testing.T, seed byte, front []byte) (url, pin string, want https.Digest) {
	t.Helper()
	return aKitBoxServing(t, seed, front, nil)
}

// aKitBoxWith is aKitBox that also redeems invites.
func aKitBoxWith(t *testing.T, enroller https.Enroller) (url, pin string, want https.Digest) {
	t.Helper()
	return aKitBoxServing(t, 1, boxFront, enroller)
}

func aKitBoxServing(t *testing.T, seed byte, front []byte, enroller https.Enroller) (url, pin string, want https.Digest) {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "tls")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	id, err := https.LoadIdentity(t.Context(), dir, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	want = sha256.Sum256(front)
	srv, err := https.NewServer(&https.Config{Auth: oneToken{}, Policy: openPolicy{}, Blobs: emptyStore{}, Core: noCore{}, Builds: map[https.Target]https.Digest{"linux-arm64": want},
		Enroller: enroller, ClientKit: oneBuildKit{key: boxKey(seed), bin: front}, Pin: id.Pin, Log: slog.New(slog.NewTextHandler(io.Discard, nil))})
	if err != nil {
		t.Fatal(err)
	}
	hs := srv.HTTPServer(&id)
	ts := httptest.NewUnstartedServer(hs.Handler)
	ts.Config.HTTP2 = hs.HTTP2
	ts.EnableHTTP2 = true
	ts.TLS = https.ServerTLS(&id.Cert)
	ts.StartTLS()
	t.Cleanup(ts.Close)
	return ts.URL, id.Pin.String(), want
}

// laptop is a rig whose running front is the file laptopFront, in a directory the test owns.
func laptop(t *testing.T, env map[string]string) (*rig, string) {
	t.Helper()
	r := newRig(t, "")
	dir := t.TempDir()
	if err := os.Chmod(dir, 0o755); err != nil { //nolint:gosec // a laptop's own bin directory
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "frostline")
	if err := os.WriteFile(exe, laptopFront, 0o755); err != nil { //nolint:gosec // a test binary
		t.Fatal(err)
	}
	r.app.executable = exe
	r.app.updateSmoke = func(context.Context, string) error { return nil }
	r.app.selfBuild = func() (https.Build, error) {
		return https.Build{Target: "linux-arm64", Digest: sha256.Sum256(laptopFront)}, nil
	}
	getenv := r.app.getenv
	r.app.getenv = func(k string) string {
		if v, ok := env[k]; ok {
			return v
		}
		return getenv(k)
	}
	return r, exe
}

func saveBox(t *testing.T, r *rig, url, pin string) {
	t.Helper()
	saveBoxAs(t, r, "box", 1, url, pin, true)
}

// saveBoxAs saves a context whose box has core key seed; origin says this laptop's front came from that box.
func saveBoxAs(t *testing.T, r *rig, name string, seed byte, url, pin string, origin bool) {
	t.Helper()
	store, err := remote.OpenStore(r.conf, true)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	if err = store.Save(&remote.Context{Name: name, URL: url, Pin: pin, Core: boxCore(seed)}, loginToken); err != nil {
		t.Fatal(err)
	}
	if origin {
		if err = store.SetOrigin(&remote.Origin{Core: boxCore(seed), Context: name}); err != nil {
			t.Fatal(err)
		}
	}
}

func readFile(path string) string {
	b, err := os.ReadFile(path) // #nosec G304 -- a test's own file
	if err != nil {
		return "<" + err.Error() + ">"
	}
	return string(b)
}

// `frostline update` replaces the front with the build the context's box pins, keeps the old one, and --rollback brings it
// back. No context, no update.
func TestUpdateVerbReplacesAndRollsBack(t *testing.T) {
	url, pin, want := aKitBox(t)
	r, exe := laptop(t, nil)
	if code := r.run(t, "update"); code == 0 || readFile(exe) != string(laptopFront) {
		t.Fatalf("no context: %d %s", code, r.stderr)
	}
	saveBox(t, r, url, pin)
	if code := r.run(t, "update", "--json"); code != 0 || readFile(exe) != string(boxFront) || readFile(exe+".prev") != string(laptopFront) ||
		!strings.Contains(r.stdout.String(), `"to":"`+want.String()+`"`) || strings.Contains(r.stdout.String()+r.stderr.String(), loginToken) {
		t.Fatalf("update: %d %s %s", code, r.stdout, r.stderr)
	}
	if code := r.run(t, "update", "--rollback"); code != 0 || readFile(exe) != string(laptopFront) {
		t.Fatalf("rollback: %d %s", code, r.stderr)
	}
	if code := r.run(t, "update", "--bogus"); code == 0 {
		t.Fatal("an unknown flag was accepted")
	}
}

// A machine that has the kit's updater (a box) keeps its own `update` until a context is chosen: --context, FROSTLINE_CONTEXT or a
// saved current one make `frostline update` follow that box, with its name in the answer, as it does on a laptop.
func TestUpdateOnAKitHostFollowsAChosenContext(t *testing.T) {
	urlA, pinA, _ := aKitBox(t)
	otherFront := []byte("front of the other box")
	urlB, pinB, _ := aKitBoxOf(t, 2, otherFront)
	kitHost := func(t *testing.T, env map[string]string) (*rig, string) {
		r, exe := laptop(t, env)
		r.app.updater = filepath.Join(t.TempDir(), "frostline_update.py")
		if err := os.WriteFile(r.app.updater, []byte("#!/usr/bin/python3\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		return r, exe
	}
	t.Run("no context keeps the kit's updater", func(t *testing.T) {
		r, exe := kitHost(t, nil)
		if code := r.run(t, "update"); code != 98 || *r.local != 1 || readFile(exe) != string(laptopFront) {
			t.Fatalf("code %d local %d front %q err %s", code, *r.local, readFile(exe), r.stderr)
		}
	})
	t.Run("a saved current context self-updates from its box", func(t *testing.T) {
		r, exe := kitHost(t, nil)
		saveBox(t, r, urlA, pinA)
		if code := r.run(t, "update"); code != 0 || *r.local != 0 || readFile(exe) != string(boxFront) || !strings.Contains(r.stdout.String(), "from box box") {
			t.Fatalf("code %d local %d front %q out %s err %s", code, *r.local, readFile(exe), r.stdout, r.stderr)
		}
	})
	t.Run("--context names the box and moves the origin", func(t *testing.T) {
		r, exe := kitHost(t, nil)
		saveBoxAs(t, r, "a", 1, urlA, pinA, true)
		saveBoxAs(t, r, "b", 2, urlB, pinB, false)
		if code := r.run(t, "--context", "b", "update"); code != 0 || *r.local != 0 || readFile(exe) != string(otherFront) ||
			!strings.Contains(r.stdout.String(), "from box b") || !strings.Contains(r.stdout.String(), "now follows box b") {
			t.Fatalf("code %d local %d front %q out %s err %s", code, *r.local, readFile(exe), r.stdout, r.stderr)
		}
	})
	t.Run("FROSTLINE_CONTEXT chooses the box", func(t *testing.T) {
		r, exe := kitHost(t, map[string]string{"FROSTLINE_CONTEXT": "b"})
		saveBoxAs(t, r, "a", 1, urlA, pinA, true)
		saveBoxAs(t, r, "b", 2, urlB, pinB, false)
		if code := r.run(t, "update"); code != 0 || readFile(exe) != string(otherFront) {
			t.Fatalf("code %d front %q err %s", code, readFile(exe), r.stderr)
		}
	})
	t.Run("serve's own children never follow a saved context", func(t *testing.T) {
		r, exe := kitHost(t, map[string]string{"FROSTLINE_SERVE_CHILD": "1"})
		saveBox(t, r, urlA, pinA)
		if code := r.run(t, "update"); code != 98 || readFile(exe) != string(laptopFront) {
			t.Fatalf("code %d front %q err %s", code, readFile(exe), r.stderr)
		}
	})
}

// With several contexts and none current, `update` asks for the box by name instead of saying there is no context.
func TestUpdateWithSeveralContextsAsksForTheBox(t *testing.T) {
	urlA, pinA, _ := aKitBox(t)
	r, exe := laptop(t, nil)
	saveBoxAs(t, r, "a", 1, urlA, pinA, false)
	saveBoxAs(t, r, "b", 1, urlA, pinA, false)
	if err := os.Remove(filepath.Join(r.conf, "contexts", "current")); err != nil { // several contexts, none current
		t.Fatal(err)
	}
	if code := r.run(t, "update"); code == 0 || readFile(exe) != string(laptopFront) ||
		!strings.Contains(r.stderr.String(), "frostline update --context NAME (a, b)") || strings.Contains(r.stderr.String(), "frostline login INVITE") {
		t.Fatalf("code %d err %s", code, r.stderr)
	}
	if code := r.run(t, "--context", "a", "update"); code != 0 || readFile(exe) != string(boxFront) {
		t.Fatalf("named: %d %s", code, r.stderr)
	}
}

// A client_update refusal during a call updates the front once and runs the same command again with FROSTLINE_UPDATED set;
// the same refusal after that, an opt-out, or a command that read stdin each give the ordinary message and run nothing.
func TestStaleCallUpdatesAndRunsAgain(t *testing.T) {
	url, pin, want := aKitBox(t)
	stale := func(r *rig) {
		r.app.dial = func(remote.Resolved) (remoteCaller, error) {
			return staleRemote{want}, nil
		}
	}
	t.Run("updates and runs again", func(t *testing.T) {
		r, exe := laptop(t, nil)
		saveBox(t, r, url, pin)
		stale(r)
		var ran []string
		var ranEnv []string
		r.app.exec = func(path string, argv, env []string) int {
			ran, ranEnv = append([]string{path}, argv...), env
			return 0
		}
		if code := r.run(t, "tap", "1", "2"); code != 0 || strings.Join(ran, " ") != exe+" tap 1 2" || readFile(exe) != string(boxFront) {
			t.Fatalf("code %d ran %v front %q err %s", code, ran, readFile(exe), r.stderr)
		}
		if !strings.Contains(strings.Join(ranEnv, "\n"), "FROSTLINE_UPDATED=1") || !strings.Contains(r.stderr.String(), "updated to the box's build") {
			t.Fatalf("env %v stderr %s", ranEnv, r.stderr)
		}
	})
	for name, env := range map[string]map[string]string{"after one update": {"FROSTLINE_UPDATED": "1"}, "opted out": {selfUpdateOff: "1"}} {
		t.Run(name, func(t *testing.T) {
			r, exe := laptop(t, env)
			saveBox(t, r, url, pin)
			stale(r)
			r.app.exec = func(string, []string, []string) int { t.Fatal("ran again"); return 0 }
			if code := r.run(t, "tap", "1", "2"); code != 2 || readFile(exe) != string(laptopFront) || !strings.Contains(r.stderr.String(), "frostline update") {
				t.Fatalf("code %d front %q err %s", code, readFile(exe), r.stderr)
			}
		})
	}
	t.Run("a box that names another build", func(t *testing.T) {
		r, exe := laptop(t, nil)
		saveBox(t, r, url, pin)
		r.app.dial = func(remote.Resolved) (remoteCaller, error) {
			return staleRemote{sha256.Sum256([]byte("not the manifest's"))}, nil
		}
		r.app.exec = func(string, []string, []string) int { t.Fatal("ran again"); return 0 }
		if code := r.run(t, "tap", "1", "2"); code != 2 || readFile(exe) != string(laptopFront) {
			t.Fatalf("code %d front %q err %s", code, readFile(exe), r.stderr)
		}
	})
}

type staleRemote struct{ want https.Digest }

func (s staleRemote) Call(context.Context, *wire.Call, *callerio.Transfer, local.Streams, <-chan os.Signal, local.ArtifactSink) (wire.Exit, error) {
	return wire.Exit{}, &https.UpdateRequired{Target: "linux-arm64", Want: s.want}
}

// Every context runs the one front, so only the box it came from updates it by itself (B1); a rollback turns self-update off
// until the next explicit update (S2); an explicit update from another box moves the origin and says so.
func TestAutoUpdateFollowsTheOriginOnly(t *testing.T) {
	urlA, pinA, _ := aKitBox(t)
	otherFront := []byte("front of the other box")
	urlB, pinB, _ := aKitBoxOf(t, 2, otherFront)
	staleFor := func(r *rig, front []byte) {
		r.app.dial = func(remote.Resolved) (remoteCaller, error) { return staleRemote{sha256.Sum256(front)}, nil }
		r.app.exec = func(string, []string, []string) int { return 0 }
	}
	t.Run("another box never replaces the front", func(t *testing.T) {
		r, exe := laptop(t, nil)
		saveBoxAs(t, r, "a", 1, urlA, pinA, true)
		saveBoxAs(t, r, "b", 2, urlB, pinB, false)
		staleFor(r, otherFront)
		if code := r.run(t, "--context", "b", "tap", "1", "2"); code != 2 || readFile(exe) != string(laptopFront) || !strings.Contains(r.stderr.String(), "box a's build") ||
			!strings.Contains(r.stderr.String(), "update --context b") {
			t.Fatalf("code %d front %q err %s", code, readFile(exe), r.stderr)
		}
	})
	t.Run("an explicit update moves the origin", func(t *testing.T) {
		r, exe := laptop(t, nil)
		saveBoxAs(t, r, "a", 1, urlA, pinA, true)
		saveBoxAs(t, r, "b", 2, urlB, pinB, false)
		if code := r.run(t, "--context", "b", "update"); code != 0 || readFile(exe) != string(otherFront) || !strings.Contains(r.stdout.String(), "now follows box b") {
			t.Fatalf("code %d front %q out %s err %s", code, readFile(exe), r.stdout, r.stderr)
		}
		store, err := remote.OpenStore(r.conf, false)
		if err != nil {
			t.Fatal(err)
		}
		defer store.Close()
		if o, ok, oerr := store.Origin(); oerr != nil || !ok || o.Context != "b" || o.Core != boxCore(2) || o.Seq != 5 {
			t.Fatalf("origin %+v %v %v", o, ok, oerr)
		}
	})
	t.Run("a rollback pins until an explicit update", func(t *testing.T) {
		r, exe := laptop(t, nil)
		saveBox(t, r, urlA, pinA)
		if code := r.run(t, "update"); code != 0 {
			t.Fatalf("update %d %s", code, r.stderr)
		}
		if code := r.run(t, "update", "--rollback"); code != 0 || readFile(exe) != string(laptopFront) || !strings.Contains(r.stdout.String(), "will not update itself") {
			t.Fatalf("rollback %d %s %s", code, r.stdout, r.stderr)
		}
		r.stderr.Reset()
		staleFor(r, boxFront)
		if code := r.run(t, "tap", "1", "2"); code != 2 || readFile(exe) != string(laptopFront) || !strings.Contains(r.stderr.String(), "self-update is off after a rollback") {
			t.Fatalf("pinned: %d front %q err %s", code, readFile(exe), r.stderr)
		}
		if code := r.run(t, "update"); code != 0 || readFile(exe) != string(boxFront) {
			t.Fatalf("explicit update %d front %q %s", code, readFile(exe), r.stderr)
		}
		store, err := remote.OpenStore(r.conf, false)
		if err != nil {
			t.Fatal(err)
		}
		defer store.Close()
		if o, _, _ := store.Origin(); o.Pinned {
			t.Fatal("the explicit update left self-update pinned off")
		}
	})
}

// The installer's login (INVITE --set-origin) checks the box's signed manifest against the invite's core key and records
// where this front came from; a core key that did not sign it fails and records nothing.
func TestLoginSetsTheOrigin(t *testing.T) {
	url, pin, _ := aKitBoxWith(t, oneInvite{})
	host, port, err := net.SplitHostPort(strings.TrimPrefix(url, "https://"))
	if err != nil {
		t.Fatal(err)
	}
	parsed, err := https.ParsePin(pin)
	if err != nil {
		t.Fatal(err)
	}
	pinned := signedmanifest.PinSet(map[string]string{"linux-arm64": https.Digest(sha256.Sum256(boxFront)).String()})
	invite := func(core, pinSet string) string {
		return "flinv4:" + host + ":" + port + ":" + hex.EncodeToString(parsed[:]) + ":" + core + ":" + pinSet + ":1:K7Q29XPM"
	}
	current := func(r *rig) {
		r.app.selfBuild = func() (https.Build, error) {
			return https.Build{Target: "linux-arm64", Digest: sha256.Sum256(boxFront)}, nil
		}
	}
	r, _ := laptop(t, nil)
	current(r)
	if code := r.run(t, "login", invite(boxCore(7), pinned), "--name", "box", "--set-origin"); code == 0 {
		t.Fatalf("a core key that did not sign the manifest was accepted: %s", r.stdout)
	}
	r, _ = laptop(t, nil)
	current(r)
	if code := r.run(t, "login", invite(boxCore(1), strings.Repeat("12", 32)), "--name", "box", "--set-origin"); code == 0 {
		t.Fatalf("a manifest of other builds than the invite's set an origin: %s", r.stdout)
	}
	r, _ = laptop(t, nil)
	current(r)
	if code := r.run(t, "login", invite(boxCore(1), pinned), "--name", "box", "--set-origin"); code != 0 {
		t.Fatalf("login %d %s", code, r.stderr)
	}
	store, err := remote.OpenStore(r.conf, false)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	if o, ok, oerr := store.Origin(); oerr != nil || !ok || o.Context != "box" || o.Core != boxCore(1) || o.Seq != 5 {
		t.Fatalf("origin %+v %v %v", o, ok, oerr)
	}
}

// `update --help` on a laptop prints the front's page and changes nothing; it was a usage error before (no kit updater there).
func TestUpdateHelpOnALaptop(t *testing.T) {
	r, exe := laptop(t, nil)
	if code := r.run(t, "update", "--help"); code != 0 || !strings.Contains(r.stdout.String(), "Update this laptop's frostline") ||
		readFile(exe) != string(laptopFront) {
		t.Fatalf("code %d front %q out %s err %s", code, readFile(exe), r.stdout, r.stderr)
	}
}
