package hostfacts

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/ports"
)

func cameraPicture(body string) *ports.MediaFile {
	return &ports.MediaFile{Body: strings.NewReader(body), Ext: "png", Size: int64(len(body))}
}

// The picture is in the inbox as 01.EXT with exactly its bytes when the observer is asked, the command names it, and the inbox is
// gone after, whether the observer answered or not.
func TestCameraPictureGoesThroughTheInboxAndTheInboxIsRemovedAfter(t *testing.T) {
	t.Parallel()
	for _, askErr := range []error{nil, errors.New("no answer")} {
		dir, frames := sceneFrames(t)
		var asked, seen string
		answer, err := setCamera(t.Context(), dir, "6869", cameraPicture("pixels"), func(argument string) (json.RawMessage, error) {
			asked = argument
			body, readErr := os.ReadFile(filepath.Join(frames, cameraInbox, "01.png")) //nolint:gosec // a test folder
			seen = string(body) + "/" + errString(readErr)
			return json.RawMessage(`{"status":"ok"}`), askErr
		})
		if asked != "set 6869 01.png" || seen != "pixels/" || !errors.Is(err, askErr) || (askErr == nil && string(answer) != `{"status":"ok"}`) {
			t.Fatalf("asked %q saw %q answer %s err %v", asked, seen, answer, err)
		}
		if _, err := os.Lstat(filepath.Join(frames, cameraInbox)); !os.IsNotExist(err) {
			t.Fatalf("the inbox is still there (%v)", err)
		}
	}
}

func errString(err error) string {
	if err == nil {
		return ""
	}
	return err.Error()
}

// What the guest planted at the inbox's name is removed and never followed; a folder the app made inside a leftover inbox holds
// it, and nothing is asked.
func TestCameraInboxPlantsAreRemovedNotFollowed(t *testing.T) {
	t.Parallel()
	outside := t.TempDir()
	keep := filepath.Join(outside, "keep")
	if err := os.WriteFile(keep, []byte("host"), 0o600); err != nil {
		t.Fatal(err)
	}
	for name, plant := range map[string]func(frames string) error{
		"a link to a host folder": func(frames string) error { return os.Symlink(outside, filepath.Join(frames, cameraInbox)) },
		"a leftover inbox with a link inside": func(frames string) error {
			inbox := filepath.Join(frames, cameraInbox)
			return errors.Join(os.Mkdir(inbox, 0o700), os.Symlink(keep, filepath.Join(inbox, "01.png")))
		},
		"a file at the inbox's name": func(frames string) error {
			return os.WriteFile(filepath.Join(frames, cameraInbox), []byte("x"), 0o600)
		},
	} {
		dir, frames := sceneFrames(t)
		if err := plant(frames); err != nil {
			t.Fatal(name, err)
		}
		asked := ""
		if _, err := setCamera(t.Context(), dir, "-", cameraPicture("pixels"), func(argument string) (json.RawMessage, error) {
			asked = argument
			return nil, nil
		}); err != nil || asked != "set - 01.png" {
			t.Errorf("%s: asked %q, %v", name, asked, err)
		}
		if body, err := os.ReadFile(keep); err != nil || string(body) != "host" { //nolint:gosec // a test folder
			t.Fatalf("%s: the host file changed: %q %v", name, body, err)
		}
		if entries, _ := os.ReadDir(outside); len(entries) != 1 {
			t.Fatalf("%s: the host folder changed: %v", name, entries)
		}
	}
	dir, frames := sceneFrames(t)
	if err := errors.Join(os.Mkdir(filepath.Join(frames, cameraInbox), 0o700), os.Mkdir(filepath.Join(frames, cameraInbox, "held"), 0o700)); err != nil {
		t.Fatal(err)
	}
	asked := false
	if _, err := setCamera(t.Context(), dir, "-", cameraPicture("pixels"), func(string) (json.RawMessage, error) {
		asked = true
		return nil, nil
	}); asked || !errors.Is(err, ports.ErrMediaInboxHeld) {
		t.Fatalf("a folder the app made in the inbox: asked %v, %v", asked, err)
	}
}
