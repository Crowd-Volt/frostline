package private

import (
	"errors"
	"fmt"
	"io"
	"strings"
)

// KeyEnv names the file of the key a caller holds: every call of it opens the private devices of that key. It names the file, never
// the key.
const KeyEnv = "FROSTLINE_DEVICE_KEY"

// The length of a key: MakeKey is a line that makes a good one.
const (
	minKey = 32
	maxKey = 256
)

// MakeKey is the command that makes a key's file.
const MakeKey = "(umask 077; head -c 32 /dev/urandom | base64 > FILE)"

// KeyProblem is why key cannot be a private device's key, "" for one that can. It never repeats the key.
func KeyProblem(key string) string {
	switch {
	case len(key) < minKey || len(key) > maxKey:
		return fmt.Sprintf("a private device's key has %d to %d characters, this one has %d", minKey, maxKey, len(key))
	case strings.ContainsFunc(key, func(r rune) bool { return r <= ' ' || r > '~' }):
		return "a private device's key is one line of plain characters without a space"
	}
	return ""
}

// ReadKey reads the key a file holds: its one line. An error says what is wrong with it, never what it holds.
func ReadKey(file io.Reader) (string, error) {
	raw, err := io.ReadAll(io.LimitReader(file, maxBytes))
	if err != nil {
		return "", fmt.Errorf("the private device's key: %w", err)
	}
	key := strings.TrimSuffix(strings.TrimSuffix(string(raw), "\n"), "\r")
	if problem := KeyProblem(key); problem != "" {
		return "", errors.New(problem + "; make one with " + MakeKey)
	}
	return key, nil
}
