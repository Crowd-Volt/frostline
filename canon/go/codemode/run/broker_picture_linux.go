package run

import (
	"cmp"
	"encoding/base64"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"frostline/codemode/runverbs"
)

const (
	picturesDir = "pictures"
	// keptPictures is how many picture files a session keeps: the newest.
	keptPictures = 200
	// maxRunPictureFiles is how many pictures one run writes, the attached ones among them.
	maxRunPictureFiles = 12
	// deviceKeyEnv names the key file of a private device (up --private).
	deviceKeyEnv = "FROSTLINE_DEVICE_KEY"
)

// keepsPictures says whether the run may write one more picture. A delegated run gets no path of this account, and what a private
// device draws is not left in a file that every program of the account can read.
func (b *Broker) keepsPictures() bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.keepsPicturesLocked()
}

func (b *Broker) keepsPicturesLocked() bool {
	return !b.scoped && b.opts.State != "" && len(b.imagePaths) < maxRunPictureFiles && !slices.ContainsFunc(b.opts.Environ, func(entry string) bool {
		value, named := strings.CutPrefix(entry, deviceKeyEnv+"=")
		return named && value != ""
	})
}

// keepPicture writes a picture that the run took into its session's own output folder and names the file in result (nil: nowhere),
// false for none: the agent sees an attachment, the person it works for does not, and a second look would show another moment. The
// caller holds b.mu.
func (b *Broker) keepPicture(result map[string]any, png []byte) bool {
	path := ""
	if b.keepsPicturesLocked() {
		path = b.writePicture(png, len(b.imagePaths)+1)
	}
	if path == "" {
		return false
	}
	b.imagePaths = append(b.imagePaths, path)
	if result != nil {
		result["image_path"] = path
	}
	return true
}

// fileOnly answers a picture for which the run's answer has no place left: it lies in its file, or, with none, the caller looks again.
func (b *Broker) fileOnly(result map[string]any, encoded any) {
	result["image_attached"], result["image_reason"] = false, imagesSpent
	text, _ := encoded.(string)
	png, err := base64.StdEncoding.Strict().DecodeString(text)
	if err != nil || len(png) == 0 {
		return
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.keepPicture(result, png) {
		result["image_reason"] = imageInFile
	}
}

// writePicture is the file of one picture, "" when it cannot be written.
func (b *Broker) writePicture(png []byte, nr int) string {
	root, err := runverbs.ArtifactRoot(b.opts.Token, b.opts.State)
	if err != nil {
		return ""
	}
	workspace, err := runverbs.Workspace(b.area(root))
	if err != nil {
		return ""
	}
	folder := filepath.Join(workspace, picturesDir)
	if err = os.MkdirAll(folder, 0o700); err != nil {
		return ""
	}
	path := filepath.Join(folder, fmt.Sprintf("%s-%d.png", b.opts.RunID, nr))
	file, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600) //nolint:gosec // G304: a new file of the session's own folder
	if err != nil {
		return ""
	}
	_, err = file.Write(png)
	if closeErr := file.Close(); err != nil || closeErr != nil {
		_ = os.Remove(path)
		return ""
	}
	dropPictures(folder)
	return path
}

// dropPictures leaves folder its newest pictures; one that cannot be read or removed stays.
func dropPictures(folder string) {
	entries, err := os.ReadDir(folder)
	if err != nil || len(entries) <= keptPictures {
		return
	}
	type picture struct {
		made time.Time
		name string
	}
	all := make([]picture, 0, len(entries))
	for _, entry := range entries {
		if info, infoErr := entry.Info(); infoErr == nil && info.Mode().IsRegular() && filepath.Ext(entry.Name()) == ".png" {
			all = append(all, picture{info.ModTime(), entry.Name()})
		}
	}
	slices.SortFunc(all, func(x, y picture) int { return cmp.Or(y.made.Compare(x.made), cmp.Compare(y.name, x.name)) })
	for _, old := range all[min(keptPictures, len(all)):] {
		_ = os.Remove(filepath.Join(folder, old.name))
	}
}

// ImagePaths are the files of the run's pictures, for its reply: the attached ones and those past them.
func (b *Broker) ImagePaths() []string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return slices.Clone(b.imagePaths)
}
