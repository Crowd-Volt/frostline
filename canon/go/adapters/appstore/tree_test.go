//go:build linux

package appstore

import (
	"archive/tar"
	"bytes"
	"io"
	"os"
	"path/filepath"
	"testing"
)

func productsTar(t *testing.T, add func(w *tar.Writer)) []byte {
	t.Helper()
	var buf bytes.Buffer
	w := tar.NewWriter(&buf)
	add(w)
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	return buf.Bytes()
}

func copyBytes(body []byte) func(io.Writer, int64) (int64, error) {
	return func(w io.Writer, limit int64) (int64, error) {
		if int64(len(body)) > limit {
			return 0, os.ErrInvalid
		}
		n, err := w.Write(body)
		return int64(n), err
	}
}

func TestAProductsTreeIsExpandedFromTheCallersTarWithItsLinks(t *testing.T) {
	t.Parallel()
	body := productsTar(t, func(w *tar.Writer) {
		for _, h := range []*tar.Header{
			{Name: "Demo.xctestrun", Typeflag: tar.TypeReg, Size: 3, Mode: 0o644},
			{Name: "Debug-iphonesimulator/", Typeflag: tar.TypeDir, Mode: 0o755},
			{Name: "Debug-iphonesimulator/Demo.xctest/Demo", Typeflag: tar.TypeReg, Size: 2, Mode: 0o755},
			{Name: "Debug-iphonesimulator/Current", Typeflag: tar.TypeSymlink, Linkname: "Demo.xctest", Mode: 0o777},
		} {
			if err := w.WriteHeader(h); err != nil {
				t.Fatal(err)
			}
			if h.Size > 0 {
				_, _ = w.Write(make([]byte, h.Size))
			}
		}
	})
	dst := filepath.Join(t.TempDir(), "products")
	if err := ExtractTree(t.Context(), copyBytes(body), 1<<20, dst); err != nil {
		t.Fatal(err)
	}
	if got, err := os.Readlink(filepath.Join(dst, "Debug-iphonesimulator", "Current")); err != nil || got != "Demo.xctest" {
		t.Fatalf("link %q %v", got, err)
	}
	if info, err := os.Stat(filepath.Join(dst, "Debug-iphonesimulator", "Demo.xctest", "Demo")); err != nil || info.Mode().Perm() != 0o700 {
		t.Fatalf("binary %v %v", info, err)
	}
}

func TestAProductsTarThatEscapesItsFolderIsRefused(t *testing.T) {
	t.Parallel()
	for name, h := range map[string]*tar.Header{
		"a parent path":    {Name: "../outside", Typeflag: tar.TypeReg, Size: 0, Mode: 0o644},
		"an absolute link": {Name: "link", Typeflag: tar.TypeSymlink, Linkname: "/etc/passwd", Mode: 0o777},
		"a hard link":      {Name: "hard", Typeflag: tar.TypeLink, Linkname: "other", Mode: 0o644},
		"a device":         {Name: "dev", Typeflag: tar.TypeChar, Mode: 0o644},
	} {
		body := productsTar(t, func(w *tar.Writer) {
			if err := w.WriteHeader(h); err != nil {
				t.Fatal(err)
			}
		})
		root := t.TempDir()
		if err := ExtractTree(t.Context(), copyBytes(body), 1<<20, filepath.Join(root, "p")); err == nil {
			t.Errorf("%s was accepted", name)
		}
		if _, err := os.Lstat(filepath.Join(root, "outside")); err == nil {
			t.Errorf("%s wrote outside the folder", name)
		}
	}
}

func TestAProductsTarOverItsLimitIsRefusedBeforeItIsRead(t *testing.T) {
	t.Parallel()
	if err := ExtractTree(t.Context(), copyBytes(make([]byte, 4096)), 1024, filepath.Join(t.TempDir(), "p")); err == nil {
		t.Fatal("an archive over its limit was accepted")
	}
}
