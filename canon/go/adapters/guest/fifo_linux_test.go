package guest

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"syscall"
	"testing"
)

func TestWriteFIFOReachesItsReader(t *testing.T) {
	dir, folder := openTemp(t)
	path := filepath.Join(folder, "ask")
	if err := syscall.Mkfifo(path, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := dir.WriteFIFO(context.Background(), "ask", []byte("one\n")); !errors.Is(err, ErrNoReader) {
		t.Fatalf("a FIFO nobody holds open: %v", err)
	}
	reader, err := os.OpenFile(path, os.O_RDWR, 0) //nolint:gosec // a test folder
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = reader.Close() }()
	if err := dir.WriteFIFO(context.Background(), "ask", []byte("two\n")); err != nil {
		t.Fatal(err)
	}
	got := make([]byte, 16)
	if n, err := reader.Read(got); err != nil || string(got[:n]) != "two\n" {
		t.Fatalf("read %q %v", got[:n], err)
	}
}

func TestWriteFIFOWritesNothingElse(t *testing.T) {
	dir, folder := openTemp(t)
	ctx := context.Background()
	if err := dir.WriteFIFO(ctx, "absent", []byte("x")); !errors.Is(err, ErrNoReader) {
		t.Fatalf("an absent name: %v", err)
	}
	regular := filepath.Join(folder, "regular")
	if err := os.WriteFile(regular, []byte("kept"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := dir.WriteFIFO(ctx, "regular", []byte("x")); !errors.Is(err, ErrNotRegular) {
		t.Fatalf("a regular file in the FIFO's place: %v", err)
	}
	// a link to a FIFO that has a reader: the link is not followed, so its target gets nothing
	outside := filepath.Join(t.TempDir(), "outside")
	if err := syscall.Mkfifo(outside, 0o600); err != nil {
		t.Fatal(err)
	}
	reader, err := os.OpenFile(outside, os.O_RDWR|syscall.O_NONBLOCK, 0) //nolint:gosec // a test folder
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = reader.Close() }()
	for _, target := range []string{outside, regular} {
		link := filepath.Join(folder, "link")
		_ = os.Remove(link)
		if err := os.Symlink(target, link); err != nil {
			t.Fatal(err)
		}
		if err := dir.WriteFIFO(ctx, "link", []byte("x")); !errors.Is(err, ErrEscape) {
			t.Fatalf("a link to %s: %v", target, err)
		}
	}
	if kept, _ := os.ReadFile(regular); string(kept) != "kept" { //nolint:gosec // a test folder
		t.Fatalf("the regular file holds %q", kept)
	}
	if n, err := syscall.Read(int(reader.Fd()), make([]byte, 8)); !errors.Is(err, syscall.EAGAIN) {
		t.Fatalf("something reached the FIFO behind the link: %d %v", n, err)
	}
	for _, bad := range []string{"", "a/b", ".."} {
		if err := dir.WriteFIFO(ctx, bad, []byte("x")); !errors.Is(err, ErrEscape) {
			t.Errorf("name %q: %v", bad, err)
		}
	}
	if err := dir.WriteFIFO(ctx, "absent", make([]byte, maxFIFOMessage+1)); !errors.Is(err, ErrTooLarge) {
		t.Errorf("a message that could be written in part: %v", err)
	}
}
