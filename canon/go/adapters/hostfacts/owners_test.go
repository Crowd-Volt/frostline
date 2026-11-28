package hostfacts

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"
)

// book is an in-memory OwnerBook: "device:NAME" and "run:ID" keys; a key in fail answers an error.
type book struct {
	owners   map[string]string
	fail     map[string]bool
	sessions map[string][]byte // session store key ("@solo" or a device) to its record
}

func (b book) SessionDoc(_ context.Context, key string) ([]byte, bool, error) {
	if b.fail["session:"+key] {
		return nil, false, errBook
	}
	doc, ok := b.sessions[key]
	return doc, ok, nil
}

var errBook = errors.New("store unavailable")

func (b book) lookup(key string) (string, bool, error) {
	if b.fail[key] {
		return "", false, errBook
	}
	o, ok := b.owners[key]
	return o, ok, nil
}

func (b book) DeviceOwner(_ context.Context, device string) (string, bool, error) {
	return b.lookup("device:" + device)
}

func (b book) RunOwner(_ context.Context, run string) (string, bool, error) {
	return b.lookup("run:" + run)
}

// An owner.json in the device folder is never read: device code can write the state tree it sees.
func TestOwnerIgnoresOwnerJSON(t *testing.T) {
	h := host(t)
	dir := filepath.Join(h.State, "frostline-agent", "devices", "bob")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "owner.json"), []byte(`{"owner":"alice"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if o, ok, err := h.Owner("bob"); ok || err != nil {
		t.Fatalf("forged owner.json read: %q %v %v", o, ok, err)
	}
	h.Owners = nil
	if _, _, err := h.Owner("alice"); !errors.Is(err, ErrNoOwnerBook) {
		t.Fatalf("no store: %v, want ErrNoOwnerBook (never \"no owner\")", err)
	}
}
