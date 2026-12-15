package serve

import (
	"encoding/json"
	"errors"
	"net"
	"net/netip"
	"time"

	"context"
	"crypto/sha256"
	"frostline/api/wire"
	"testing"

	"frostline/api/https"
	"frostline/api/signedmanifest"
	"frostline/cli/remote"
	"frostline/cli/servebox"
	"strings"
)

// REVIEW-1690 B1 probe: a laptop logged in to two boxes. Box A installed the front; box B is a box whose admin the laptop
// does not trust with its other contexts. An update through B's context (what autoUpdate does on any client_update
// refusal from B) must not silently replace the front that A's contexts also run. Today it does, and the next call to A
// flips it back: every box the laptop is a member of can replace the binary that holds every other box's token.
func TestRVB1690OtherBoxReplacesFront(t *testing.T) {
	kitA, digestA := kitWith(t, []byte("front of box A"), []byte("front of box A"), []byte(stubInstaller))
	kitB, digestB := kitWith(t, []byte("front of box B (other admin)"), []byte("front of box B (other admin)"), []byte(stubInstaller))
	a := newUpdater(t, kitA, digestA)
	b := newUpdater(t, kitB, digestB)
	exe := a.exe // the one front on the laptop
	if res, err := remote.Update(context.Background(), &a.rc, a.self, exe, remote.UpdateOptions{Want: digestA, Smoke: smokeOK}); err != nil || !res.Changed {
		t.Fatalf("update from A: %+v %v", res, err)
	}
	origin := remote.Origin{Core: a.rc.Core, Context: "A"}
	cur := https.Build{Target: "linux-arm64", Digest: sha256.Sum256([]byte("front of box A"))}
	// what autoUpdate asks for on a client_update refusal from B: the front's origin is A
	res, err := remote.Update(context.Background(), &b.rc, cur, exe, remote.UpdateOptions{Want: digestB, Smoke: smokeOK, Auto: true, Origin: &origin})
	if err == nil && res.Changed || !errors.Is(err, remote.ErrOrigin) {
		t.Fatalf("box B replaced the front A installed (now %q); A's next client_update flips it back: %v", a.read(t, exe), err)
	}
	if got := a.read(t, exe); got != "front of box A" {
		t.Fatalf("the front is %q", got)
	}
}

// REVIEW-1690 B2 probe: anything that runs as the member on the box can read the member serve's TLS key (it is the
// member's own 0600 file) and the member's token store. Here the real serve stops and a "serve" started by the same uid with
// the same key, but with a kit of its own choosing, answers the laptop. The laptop's only trust anchor is that key, so the
// update installs the attacker's front (and autoUpdate would then exec it). The laptop must not accept a front that the
// member uid alone can produce.
func TestRVB1690MemberUIDPushesFront(t *testing.T) {
	kit, digest := kitWithPin(t)
	u := newUpdater(t, kit, digest)
	u.r.stop()
	<-u.r.done
	evilFront := []byte("#!/bin/sh\necho owned\n")
	evilKit, evilDigest := kitWith(t, evilFront, evilFront, []byte(stubInstaller))
	ready := make(chan net.Addr, 1)
	opts := Options{Log: Discard(), Tokens: sqliteBackend, Dirs: u.r.dirs, CoreSocket: fakeCore(t, func(*wire.Conn, wire.Call) {}), Kit: evilKit,
		Listen: servebox.Listen{Addr: netip.MustParseAddrPort(u.r.addr.String())},
		Ready:  func(addr net.Addr, _ https.Pin) { ready <- addr }}
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	done := make(chan error, 1)
	go func() { done <- Run(ctx, &opts) }()
	select {
	case <-ready:
	case err := <-done:
		t.Fatalf("impostor serve: %v", err)
	case <-time.After(10 * time.Second):
		t.Fatal("impostor did not listen")
	}
	res, err := remote.Update(context.Background(), &u.rc, u.self, u.exe, remote.UpdateOptions{Want: evilDigest, Smoke: smokeOK})
	if err == nil && res.Changed {
		t.Fatalf("the laptop installed a front only the member uid vouched for: %q (kit pin was %s)", u.read(t, u.exe), digest)
	}
}

// The stronger impostor: it also answers the manifest call itself, signing with a key of its own making. The laptop holds
// the fingerprint of the real core's key, so the signature is refused before a byte is downloaded.
func TestRVB1690ImpostorSignsItself(t *testing.T) {
	kit, digest := kitWithPin(t)
	u := newUpdater(t, kit, digest)
	u.r.stop()
	<-u.r.done
	evilFront := []byte("#!/bin/sh\necho owned\n")
	evilKit, evilDigest := kitWith(t, evilFront, evilFront, []byte(stubInstaller))
	own := &signedmanifest.Signer{State: t.TempDir(), Kit: evilKit}
	sock := fakeCore(t, func(conn *wire.Conn, call wire.Call) {
		if call.Verb != "_enroll" {
			return
		}
		m, _ := own.Signed()
		raw, _ := json.Marshal(m)
		_ = conn.Send(wire.Accepted{Call: "srv"})
		_ = conn.Send(wire.Exit{Code: 0, Result: raw})
	})
	ready := make(chan net.Addr, 1)
	opts := Options{Log: Discard(), Tokens: sqliteBackend, Dirs: u.r.dirs, CoreSocket: sock, Kit: evilKit,
		Listen: servebox.Listen{Addr: netip.MustParseAddrPort(u.r.addr.String())},
		Ready:  func(addr net.Addr, _ https.Pin) { ready <- addr }}
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	go func() { _ = Run(ctx, &opts) }()
	select {
	case <-ready:
	case <-time.After(10 * time.Second):
		t.Fatal("impostor did not listen")
	}
	res, err := remote.Update(context.Background(), &u.rc, u.self, u.exe, remote.UpdateOptions{Want: evilDigest, Smoke: smokeOK})
	if err == nil || res.Changed || u.read(t, u.exe) != string(oldFront) || !strings.Contains(err.Error(), "not this box's core key") {
		t.Fatalf("self-signed impostor: %+v %v front %q", res, err, u.read(t, u.exe))
	}
}
