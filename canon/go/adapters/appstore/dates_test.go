//go:build linux

package appstore

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/ports"
)

// An app reads the date of its own files as the day it was built, so the copy that a phone runs has the dates of the original.
func TestAnAppsFilesKeepTheirDates(t *testing.T) {
	built := time.Date(2025, 12, 17, 9, 30, 12, 0, time.UTC)
	for name, date := range map[string]time.Time{"built last year": built, "no date": {}, "from the future": time.Now().Add(48 * time.Hour)} {
		t.Run(name, func(t *testing.T) {
			for shown, body := range map[string][]byte{"Demo.app": datedTar(t, "", date), "Demo.tar.gz": datedTar(t, "Demo.app/", date), "Demo.zip": datedZip(t, date)} {
				s := testStore(t)
				began := time.Now().Add(-time.Second)
				st, err := s.Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, body)), Root: shown, Shown: shown, Tree: shown == "Demo.app"})
				if err != nil {
					t.Fatal(err)
				}
				added, err := s.Install(st, &ports.AppPlan{})
				if err != nil {
					t.Fatal(err)
				}
				_ = st.Close()
				files := []string{"Info.plist"}
				if shown == "Demo.tar.gz" {
					files = append(files, "Again.plist")
				}
				for _, file := range files {
					info, statErr := os.Stat(filepath.Join(added.Path, file))
					if statErr != nil {
						t.Fatal(statErr)
					}
					if got := info.ModTime(); date.Equal(built) != got.Equal(built) || (!date.Equal(built) && (got.Before(began) || got.After(time.Now()))) {
						t.Errorf("%s: %s is of %v", shown, file, got)
					}
				}
				if folder, statErr := os.Stat(added.Path); statErr != nil || folder.ModTime().Before(began) {
					t.Errorf("%s: the app's folder has to say when it was filed: %v, %v", shown, folder, statErr)
				}
			}
		})
	}
}

// datedTar has a second name for Info.plist too (a hard link), but only as an archive: an app folder's copy refuses one.
func datedTar(t *testing.T, folder string, date time.Time) []byte {
	t.Helper()
	var out bytes.Buffer
	w := tar.NewWriter(&out)
	entries := goodApp()
	if folder != "" {
		entries = append(entries, entry{name: "Again.plist", typeflag: tar.TypeLink, link: folder + "Info.plist"})
	}
	for _, e := range entries {
		h := &tar.Header{Name: folder + e.name, Mode: e.mode, Typeflag: e.typeflag, Linkname: e.link, ModTime: date, Format: tar.FormatPAX}
		if h.Typeflag == 0 {
			h.Typeflag, h.Size = tar.TypeReg, int64(len(e.body))
		}
		if h.Mode == 0 {
			h.Mode = 0o644
		}
		if err := w.WriteHeader(h); err != nil {
			t.Fatal(err)
		}
		if h.Typeflag == tar.TypeReg {
			_, _ = w.Write([]byte(e.body))
		}
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	return out.Bytes()
}

func datedZip(t *testing.T, date time.Time) []byte {
	t.Helper()
	var out bytes.Buffer
	w := zip.NewWriter(&out)
	for _, e := range goodApp() {
		if e.typeflag != 0 && e.typeflag != tar.TypeReg {
			continue
		}
		f, err := w.CreateHeader(&zip.FileHeader{Name: "Demo.app/" + e.name, Method: zip.Deflate, Modified: date})
		if err != nil {
			t.Fatal(err)
		}
		_, _ = f.Write([]byte(e.body))
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	return out.Bytes()
}
