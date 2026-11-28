package rn

import (
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"testing"
)

// ptWriteFile writes a scratch file, making its folders.
func ptWriteFile(t *testing.T, path, content string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
}

func ptReadScratch(t *testing.T, path string) string {
	t.Helper()
	data, err := os.ReadFile(path) //nolint:gosec // a test reading its own scratch file
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

// ptWriteScript writes an executable shell script into dir.
func ptWriteScript(t *testing.T, dir, name, body string) string {
	t.Helper()
	path := filepath.Join(dir, name)
	ptWriteFile(t, path, "#!/bin/sh\n"+body)
	ptChmod(t, path, 0o700)
	return path
}

// ptBlob is n deterministic, incompressible-looking bytes.
func ptBlob(n int) []byte {
	out := make([]byte, 0, n+32)
	for i := uint64(0); len(out) < n; i++ {
		var counter [8]byte
		binary.BigEndian.PutUint64(counter[:], i)
		sum := sha256.Sum256(counter[:])
		out = append(out, sum[:]...)
	}
	return out[:n]
}

// ptListFiles is every regular file under root, relative, sorted.
func ptListFiles(t *testing.T, root string) []string {
	t.Helper()
	entries, err := pushWalkTree(root)
	if err != nil {
		t.Fatal(err)
	}
	var out []string
	for _, e := range entries {
		if e.mode.IsRegular() {
			out = append(out, e.rel)
		}
	}
	sort.Strings(out)
	return out
}

func ptFileMap(t *testing.T, root string, files map[string]string) {
	t.Helper()
	for rel, content := range files {
		ptWriteFile(t, filepath.Join(root, rel), content)
	}
}

func ptInfoPlistXML(pairs ...string) string {
	var b strings.Builder
	b.WriteString(`<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>`)
	for i := 0; i+1 < len(pairs); i += 2 {
		b.WriteString("<key>" + pairs[i] + "</key><string>" + pairs[i+1] + "</string>")
	}
	b.WriteString("</dict></plist>\n")
	return b.String()
}

const ptDemoInfoPlist = "DTXcode\x002620\x00DTXcodeBuild\x00x\x00DTSDKName\x00sim\x00DTSDKBuild\x00y"

func ptDemoInfo() string {
	return ptInfoPlistXML(strings.Split(ptDemoInfoPlist, "\x00")...)
}

func ptSha256Hex(s string) string {
	sum := sha256.Sum256([]byte(s))
	return hex.EncodeToString(sum[:])
}

func ptMust(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func ptChmod(t *testing.T, path string, mode os.FileMode) {
	t.Helper()
	ptMust(t, os.Chmod(path, mode)) //nolint:gosec // scratch files with the modes the test is about
}

// ptWantError fails unless err is a refusal with exactly this message.
func ptWantError(t *testing.T, err error, message string) {
	t.Helper()
	if err == nil || err.Error() != message {
		t.Fatalf("error %v, want %q", err, message)
	}
}
