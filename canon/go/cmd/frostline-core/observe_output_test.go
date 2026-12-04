package main

import (
	"bytes"
	"crypto/sha256"
	"errors"
	"fmt"
	"frostline/adapters/workspace/workspacetest"
	"image"
	"image/png"
	"io"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/guest"
	"frostline/adapters/pyruntime"
	"frostline/api/wire"
	"frostline/service"

	"golang.org/x/sys/unix"
)

func TestPublishCheckedScreenshot(t *testing.T) {
	t.Parallel()
	pixel := []byte{4, 8, 12, 255}
	ctx := t.Context()
	frame, err := guest.ValidatePixels(ctx, bytes.NewReader(pixel), image.Pt(1, 1), int64(len(pixel)), guest.RGBA8, sha256.Sum256(pixel))
	if err != nil {
		t.Fatal(err)
	}
	checked, err := guest.EncodeCapturePNG(ctx, &frame, time.Now(), false)
	if err != nil {
		t.Fatal(err)
	}
	// A device thread that sees the private root unmasked: staging a file there is refused for it (CheckNamespaces), so a
	// screenshot that still staged one would fail here. The picture goes out in a sealed memory file and walks no process.
	state, proc := t.TempDir(), workspacetest.HostProc(t)
	unmaskedDevice(t, proc)
	workspacetest.Cgroups(t, proc)
	bridge := legacyBridge{r: &pyruntime.Runner{State: state}, procRoot: proc}
	if _, err := bridge.work().Check(); err == nil {
		t.Fatal("the fixture admits private staging")
	}
	var stdout, artifact bytes.Buffer
	call := &service.Request{Stdout: &stdout, Artifact: func(meta wire.Artifact, fd *os.File) error {
		if meta.Name != "out" || meta.Kind != wire.ArtifactFile {
			t.Fatalf("unexpected artifact: %+v", meta)
		}
		info, statErr := fd.Stat()
		if statErr != nil || !info.Mode().IsRegular() || info.Size() != meta.Size || meta.Mode != 0 {
			t.Fatalf("artifact file %v (%v) for %+v", info, statErr, meta)
		}
		seals, sealErr := unix.FcntlInt(fd.Fd(), unix.F_GET_SEALS, 0)
		if want := unix.F_SEAL_SEAL | unix.F_SEAL_SHRINK | unix.F_SEAL_GROW | unix.F_SEAL_WRITE; sealErr != nil || seals&want != want {
			t.Fatalf("the picture is not sealed: %#x %v", seals, sealErr)
		}
		if _, writeErr := fd.WriteAt([]byte{0}, 0); writeErr == nil {
			t.Fatal("the published picture can still be written")
		}
		_, copyErr := io.Copy(&artifact, fd) // from the current offset, as the HTTPS relay reads it
		return copyErr
	}}
	if err := bridge.publishScreenshot(ctx, call, "-", &checked); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(t.TempDir(), "caller.png")
	if err := bridge.publishScreenshot(ctx, call, path, &checked); err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(stdout.Bytes(), artifact.Bytes()) {
		t.Fatal("artifact bytes differ from the stdout PNG")
	}
	if _, err := png.Decode(&artifact); err != nil {
		t.Fatalf("decode published PNG: %v", err)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatalf("core wrote the caller's destination: %v", err)
	}
	if staged, err := os.ReadDir(filepath.Join(state, "core-io")); err != nil || len(staged) != 0 {
		t.Fatalf("the screenshot staged files: %v %v", staged, err)
	}
}

// untouched fails a test that reads a screenshot over the cap.
type untouched struct{ t *testing.T }

func (u untouched) Read([]byte) (int, error) {
	u.t.Error("the oversize screenshot was read")
	return 0, io.EOF
}

func TestPublishScreenshotSizeCap(t *testing.T) {
	t.Parallel()
	var stdout bytes.Buffer
	call := &service.Request{Stdout: &stdout, Artifact: func(wire.Artifact, *os.File) error {
		t.Error("an oversize screenshot was published")
		return nil
	}}
	for _, path := range []string{"-", filepath.Join(t.TempDir(), "caller.png")} {
		for _, size := range []int64{0, maxScreenshotBytes + 1} {
			if err := publishPNG(t.Context(), call, path, untouched{t}, size); !errors.Is(err, errScreenshotArtifact) {
				t.Errorf("%s, %d bytes: %v", path, size, err)
			}
		}
	}
	if stdout.Len() != 0 {
		t.Errorf("%d bytes reached stdout", stdout.Len())
	}
}

// unmaskedDevice adds to proc one thread of a device launch unit whose mount table has no mask over anything.
func unmaskedDevice(t *testing.T, proc string) {
	t.Helper()
	peer := filepath.Join(proc, "123", "task", "123")
	must(t, os.MkdirAll(filepath.Join(peer, "ns"), 0o700))
	must(t, os.Symlink("mnt:[2]", filepath.Join(peer, "ns", "mnt")))
	must(t, os.Symlink("user:[1]", filepath.Join(peer, "ns", "user")))
	uid := os.Geteuid()
	must(t, os.WriteFile(filepath.Join(peer, "status"), []byte(fmt.Sprintf("Uid:\t%d\t%d\t%d\t%d\n", uid, uid, uid, uid)), 0o600))
	must(t, os.WriteFile(filepath.Join(peer, "cgroup"), []byte("0::/user.slice/user-999.slice/user@999.service/app.slice/ios-linux-app-x.service\n"), 0o600))
	must(t, os.WriteFile(filepath.Join(peer, "mountinfo"), []byte("26 1 0:19 / / rw - overlay overlay rw\n"), 0o600))
}
