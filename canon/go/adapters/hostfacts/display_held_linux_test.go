package hostfacts

import (
	"os"
	"path/filepath"
	"testing"

	"frostline/domain/model"
)

// The display host's page is what says that a display stands: there, held; gone again, not; a device without a frames folder says nothing.
func TestADisplayIsHeldWhileItsHostSaysSo(t *testing.T) {
	f := exitFixture(t, os.Getpid())
	root, uid := f.session.Endpoint.Root, f.session.Endpoint.UID
	held := func() bool { return displayHeld(t.Context(), root, uid, &f.session) }
	if held() {
		t.Fatal("held without a page")
	}
	page := filepath.Join(f.state, "frames-a", heldPage)
	if err := os.WriteFile(page, []byte("held at_ms=538133091\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if !held() {
		t.Fatal("the page is there and the display is not held")
	}
	if err := os.Remove(page); err != nil {
		t.Fatal(err)
	}
	if held() {
		t.Fatal("still held after the page went")
	}
	f.session.Frames = model.GuestPath{}
	if held() {
		t.Fatal("held without a frames folder")
	}
}
