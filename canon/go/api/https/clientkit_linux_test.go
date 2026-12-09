package https

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"testing"

	"frostline/api/signedmanifest"
)

type memKit struct {
	bins   map[Target][]byte
	pins   map[Target]Digest // what the signed manifest says; nil means the server's own pins
	script []byte
}

// kitKey is the core key of the tests' kits.
var kitKey = ed25519.NewKeyFromSeed(bytes.Repeat([]byte{9}, ed25519.SeedSize))

func kitFingerprint() string {
	pub, _ := kitKey.Public().(ed25519.PublicKey)
	return signedmanifest.KeyFingerprint(pub)
}

func (k *memKit) Manifest(context.Context) ([]byte, error) {
	targets := map[string]string{}
	for t, d := range k.pins {
		targets[string(t)] = d.String()
	}
	m := signedmanifest.SignManifest(kitKey, 3, targets)
	return json.Marshal(m)
}

type memFile struct{ *bytes.Reader }

func (memFile) Close() error { return nil }

// Installer fills the marker the way cli/serve's kit does, with the invite's fields in a fixed order.
func (k *memKit) Installer(inv *InstallInvite) ([]byte, error) {
	if inv.Host == "bad.example" {
		return nil, errors.New("not a host")
	}
	line := fmt.Sprintf("flinv4:%s:%d:%s:%s:%s:%d:%s", inv.Host, inv.Port, hex.EncodeToString(inv.Pin[:]), inv.Core, inv.PinSet, inv.Seq, inv.Code)
	return bytes.Replace(k.script, []byte("@INVITE_FROM_BOX@"), []byte(line), 1), nil
}

func (k *memKit) Open(t Target) (io.ReadSeekCloser, error) {
	b, ok := k.bins[t]
	if !ok {
		return nil, ErrNoClientBuild
	}
	return memFile{bytes.NewReader(b)}, nil
}

func kitHarness(t *testing.T, bins map[Target][]byte, onDisk map[Target][]byte) *harness {
	t.Helper()
	builds := map[Target]Digest{}
	for target, b := range bins {
		builds[target] = Digest(sha256.Sum256(b))
	}
	kit := &memKit{bins: onDisk, pins: builds, script: []byte("#!/bin/sh\necho install\n")}
	return newHarness(t, &harnessOpts{kit: kit, builds: builds, build: Build{Target: "linux-amd64"}})
}

func getPath(t *testing.T, h *harness, path, token string) (int, []byte, http.Header) {
	t.Helper()
	req, err := http.NewRequestWithContext(t.Context(), http.MethodGet, h.server.URL+path, nil)
	if err != nil {
		t.Fatal(err)
	}
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	req.Header.Set(HeaderClient, "linux-amd64 "+Digest{}.String()) // a stale client: these routes are for it
	resp, err := h.client.http.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }()
	b, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, b, resp.Header
}

// The installer script needs no token; the manifest, the digests and the binaries do, and a stale client may fetch them.
func TestClientKitRoutes(t *testing.T) {
	amd := []byte("amd64 front binary")
	h := kitHarness(t, map[Target][]byte{"linux-amd64": amd}, map[Target][]byte{"linux-amd64": amd})
	if code, _, _ := getPath(t, h, "/v1/install", ""); code != http.StatusNotFound { // p-invite-short: the line fetches /i/CODE
		t.Fatalf("the static installer route still answers: %d", code)
	}
	for _, path := range []string{"/v1/client/manifest", "/v1/client/linux-amd64", "/v1/client/linux-amd64.sha256"} {
		if code, body, _ := getPath(t, h, path, ""); code != http.StatusUnauthorized || bytes.Contains(body, amd) {
			t.Fatalf("%s without a token: %d %q", path, code, body)
		}
		if code, _, _ := getPath(t, h, path, "wrong"); code != http.StatusUnauthorized {
			t.Fatalf("%s with a wrong token: %d", path, code)
		}
	}
	want := Digest(sha256.Sum256(amd))
	if code, body, _ := getPath(t, h, "/v1/client/manifest", "secret-token"); code != 200 || !bytes.Contains(body, []byte(want.String())) {
		t.Fatalf("manifest: %d %s", code, body)
	}
	if code, body, _ := getPath(t, h, "/v1/client/linux-amd64.sha256", "secret-token"); code != 200 || string(body) != want.String()+"\n" {
		t.Fatalf("digest: %d %q", code, body)
	}
	code, body, head := getPath(t, h, "/v1/client/linux-amd64", "secret-token")
	if code != 200 || !bytes.Equal(body, amd) || head.Get("Content-Length") == "" {
		t.Fatalf("binary: %d %q", code, body)
	}
	for _, path := range []string{"/v1/client/darwin-arm64", "/v1/client/windows-amd64", "/v1/client/..%2f..%2fetc%2fpasswd"} {
		if code, _, _ := getPath(t, h, path, "secret-token"); code != http.StatusNotFound {
			t.Fatalf("%s: %d", path, code)
		}
	}
}

// A kit file that no longer hashes to its pin is never sent: not a byte of it, and the answer says the box is at fault.
func TestClientKitRefusesAFileThatDoesNotMatchItsPin(t *testing.T) {
	good, tampered := []byte("the pinned front"), []byte("a different front")
	h := kitHarness(t, map[Target][]byte{"linux-amd64": good}, map[Target][]byte{"linux-amd64": tampered})
	code, body, _ := getPath(t, h, "/v1/client/linux-amd64", "secret-token")
	if code != http.StatusServiceUnavailable || bytes.Contains(body, tampered) {
		t.Fatalf("tampered kit file: %d %q", code, body)
	}
}

// The client downloads, hashes what arrived and reports it; a manifest from a box with a ClientKit round-trips.
func TestClientDownloadsWhatTheBoxPins(t *testing.T) {
	amd := []byte("amd64 front binary")
	h := kitHarness(t, map[Target][]byte{"linux-amd64": amd}, map[Target][]byte{"linux-amd64": amd})
	m, err := h.client.ClientManifest(t.Context())
	if err != nil || m.Targets["linux-amd64"] != Digest(sha256.Sum256(amd)).String() || m.Seq != 3 {
		t.Fatalf("manifest %+v: %v", m, err)
	}
	if err = m.Verify(kitFingerprint()); err != nil {
		t.Fatalf("a manifest the core signed: %v", err)
	}
	var got bytes.Buffer
	d, n, err := h.client.DownloadClient(t.Context(), "linux-amd64", &got)
	if err != nil || d != Digest(sha256.Sum256(amd)) || n != int64(len(amd)) || !bytes.Equal(got.Bytes(), amd) {
		t.Fatalf("download: %v %v %d", d, err, n)
	}
	if _, _, err = h.client.DownloadClient(t.Context(), "darwin-arm64", io.Discard); err == nil {
		t.Fatal("a target the box does not ship was downloaded")
	}
}

// Without a ClientKit the routes do not exist.
func TestClientRoutesAbsentWithoutAKit(t *testing.T) {
	h := newHarness(t, &harnessOpts{})
	for _, path := range []string{"/i/K7Q29XPM", "/v1/client/manifest"} {
		if code, _, _ := getPath(t, h, path, "secret-token"); code != http.StatusNotFound {
			t.Fatalf("%s: %d", path, code)
		}
	}
}

// The signature binds the targets, the sequence number and the key: any change, or a fingerprint of another key, fails.
func TestManifestVerify(t *testing.T) {
	good := signedmanifest.SignManifest(kitKey, 7, map[string]string{"linux-arm64": Digest{1}.String()})
	if err := good.Verify(kitFingerprint()); err != nil {
		t.Fatal(err)
	}
	for name, mutate := range map[string]func(*Manifest){
		"digest":   func(m *Manifest) { m.Targets["linux-arm64"] = Digest{2}.String() },
		"sequence": func(m *Manifest) { m.Seq = 8 },
		"added":    func(m *Manifest) { m.Targets["linux-amd64"] = Digest{1}.String() },
		"unsigned": func(m *Manifest) { m.Sig = "" },
		"own key": func(m *Manifest) {
			other := ed25519.NewKeyFromSeed(bytes.Repeat([]byte{4}, ed25519.SeedSize))
			*m = signedmanifest.SignManifest(other, m.Seq, m.Targets)
		},
	} {
		m := good
		m.Targets = map[string]string{"linux-arm64": Digest{1}.String()}
		mutate(&m)
		if m.Verify(kitFingerprint()) == nil {
			t.Errorf("%s: a changed manifest verified", name)
		}
	}
	if good.Verify(Digest{5}.String()) == nil {
		t.Error("a manifest verified against another fingerprint")
	}
}

// Serve relays the core's manifest only when the core's pins are its own: a kit that changed under it is a 503.
func TestManifestMustMatchServesPins(t *testing.T) {
	amd := []byte("amd64 front binary")
	kit := &memKit{bins: map[Target][]byte{"linux-amd64": amd}, pins: map[Target]Digest{"linux-amd64": {9}}, script: []byte("#!/bin/sh\n")}
	h := newHarness(t, &harnessOpts{kit: kit, builds: map[Target]Digest{"linux-amd64": Digest(sha256.Sum256(amd))}, build: Build{Target: "linux-amd64"}})
	if code, _, _ := getPath(t, h, "/v1/client/manifest", "secret-token"); code != http.StatusServiceUnavailable {
		t.Fatalf("a manifest for other pins: %d", code)
	}
}

// getAs is a request with its own Authorization header.
func getAs(t *testing.T, h *harness, method, path, authorization string) int {
	t.Helper()
	req, err := http.NewRequestWithContext(t.Context(), method, h.server.URL+path, nil)
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set("Authorization", authorization)
	req.Header.Set(HeaderClient, "linux-amd64 "+Digest{}.String())
	resp, err := h.client.http.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }()
	_, _ = io.Copy(io.Discard, resp.Body)
	return resp.StatusCode
}

// An unused invite opens the client routes and nothing else, and showing it there never redeems it. A refused code counts
// against its source like a refused redemption, so these routes are no cheaper a place to try codes. A box without
// invites takes none.
func TestAnUnusedInviteOpensOnlyTheClientDownloads(t *testing.T) {
	bin := []byte("a front")
	builds := map[Target]Digest{"linux-arm64": Digest(sha256.Sum256(bin))}
	kit := &memKit{bins: map[Target][]byte{"linux-arm64": bin}, pins: builds, script: []byte("#!/bin/sh\n")}
	e := &fakeEnroller{}
	h := newHarness(t, &harnessOpts{kit: kit, builds: builds, build: Build{Target: "linux-amd64"}, enroller: e})
	const good, bad = "Invite K7Q29XPM", "Invite NNNNNNNN"
	for _, path := range []string{"/v1/client/manifest", "/v1/client/linux-arm64.sha256", "/v1/client/linux-arm64"} {
		if code := getAs(t, h, http.MethodGet, path, good); code != http.StatusOK {
			t.Fatalf("%s with the invite: %d", path, code)
		}
	}
	if code := getAs(t, h, http.MethodGet, "/v1/client/darwin-arm64", good); code != http.StatusNotFound {
		t.Fatalf("a target the kit lacks: %d", code)
	}
	if e.calls != 0 || e.checks != 4 {
		t.Fatalf("downloads redeemed the invite %d times and checked it %d times", e.calls, e.checks)
	}
	for method, path := range map[string]string{http.MethodPost: "/v2/call", http.MethodHead: "/v2/blob/" + Digest{1}.String(), http.MethodPut: "/v2/blob/" + Digest{1}.String(), http.MethodGet: "/v2/out/" + Digest{1}.String()} {
		code := getAs(t, h, method, path, good)
		if code == http.StatusOK || e.checks != 4 || e.calls != 0 {
			t.Fatalf("%s %s took an invite: %d", method, path, code)
		}
	}
	for i := range enrollIPFailures {
		if code := getAs(t, h, http.MethodGet, "/v1/client/manifest", bad); code != http.StatusUnauthorized {
			t.Fatalf("refusal %d: %d", i, code)
		}
	}
	asked := e.checks
	if code := getAs(t, h, http.MethodGet, "/v1/client/manifest", good); code != http.StatusTooManyRequests || e.checks != asked {
		t.Fatalf("after %d refused codes: %d, asked %d more times", enrollIPFailures, code, e.checks-asked)
	}
	none := newHarness(t, &harnessOpts{kit: kit, builds: builds, build: Build{Target: "linux-amd64"}})
	if code := getAs(t, none, http.MethodGet, "/v1/client/manifest", good); code != http.StatusUnauthorized {
		t.Fatalf("a box without invites took one: %d", code)
	}
}
