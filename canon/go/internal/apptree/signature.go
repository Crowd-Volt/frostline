package apptree

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"io/fs"
	"sort"
	"strings"
)

// Signature is what an app is by its files alone, frostline_appstage.content_signature of an .app folder: the same for one build wherever it
// lies and under any name. It is the sha256 of what these words print in the folder, less their last sha256sum:
//
//	find . -type f ! -name '._*' ! -name .DS_Store -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum
func Signature(fsys fs.FS) (string, error) {
	var names []string
	err := fs.WalkDir(fsys, ".", func(name string, d fs.DirEntry, err error) error {
		if err == nil && d.Type().IsRegular() && !strings.HasPrefix(d.Name(), "._") && d.Name() != ".DS_Store" {
			names = append(names, name)
		}
		return err
	})
	if err != nil {
		return "", fmt.Errorf("list the app: %w", err)
	}
	sort.Strings(names)
	all := sha256.New()
	for _, name := range names {
		sum, err := fileSum(fsys, name)
		if err != nil {
			return "", err
		}
		row := sum + "  ./" + name + "\n"
		if strings.ContainsAny(name, "\\\n") { // as sha256sum writes such a name
			row = "\\" + sum + "  ./" + strings.NewReplacer("\\", "\\\\", "\n", "\\n").Replace(name) + "\n"
		}
		_, _ = io.WriteString(all, row)
	}
	return hex.EncodeToString(all.Sum(nil)), nil
}

func fileSum(fsys fs.FS, name string) (string, error) {
	f, err := fsys.Open(name)
	if err != nil {
		return "", fmt.Errorf("read the app: %w", err)
	}
	defer func() { _ = f.Close() }()
	sum := sha256.New()
	if _, err = io.Copy(sum, f); err != nil {
		return "", fmt.Errorf("read %s: %w", name, err)
	}
	return hex.EncodeToString(sum.Sum(nil)), nil
}
