package machine

import (
	"net"
	"path/filepath"
	"syscall"
	"testing"
)

// Rule 2: a fifo or a socket in a bundle refuses the whole add (a fifo would hold the upload; neither is a build's).
func TestABundleWithAFifoOrASocketIsRefused(t *testing.T) {
	p := newPlace(t)
	roots := p.roots()
	fifo := makeApp(t, filepath.Join(p.project, "fifo", "MyApp.app"))
	if err := syscall.Mkfifo(filepath.Join(fifo, "pipe"), 0o644); err != nil {
		t.Fatal(err)
	}
	refused(t, roots, addArgs(fifo), "is a fifo, socket or device")
	sock := makeApp(t, filepath.Join(p.project, "s", "MyApp.app"))
	t.Chdir(sock) // bound by a relative name: the test's folder may be longer than sun_path allows
	listener, err := (&net.ListenConfig{}).Listen(t.Context(), "unix", "s")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	refused(t, roots, addArgs(sock), "is a fifo, socket or device")
}
