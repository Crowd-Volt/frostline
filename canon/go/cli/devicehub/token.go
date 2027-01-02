package devicehub

import (
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"

	"frostline/domain/lazyre"
)

// tokenPattern is a token the hub minted: 32 random bytes in hex.
var tokenPattern = lazyre.New(`^[0-9a-f]{64}$`)

// loadToken returns the hub's token from dir/token, minting it when the file is missing or rotate is set. The folder is
// made 0700 and must be this account's; the file must be a regular 0600 file of this account, else it is refused, never
// repaired: a token another account could have read is not one to keep.
func loadToken(dir string, rotate bool) (token, path string, err error) {
	if folderErr := ownFolder(dir); folderErr != nil {
		return "", "", folderErr
	}
	path = filepath.Join(dir, "token")
	if !rotate {
		token, err = readToken(path)
		if err == nil || !errors.Is(err, fs.ErrNotExist) {
			return token, path, err
		}
	}
	token, err = mintToken(dir, path)
	return token, path, err
}

func ownFolder(dir string) error {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return fmt.Errorf("make the token folder: %w", err)
	}
	info, err := os.Lstat(dir)
	if err != nil {
		return fmt.Errorf("read the token folder: %w", err)
	}
	if !info.IsDir() || !ownedByMe(info) {
		return fmt.Errorf("%s is not a folder of this account", dir)
	}
	if info.Mode().Perm()&0o077 != 0 {
		return fmt.Errorf("%s may be read by other accounts (mode %o); make it 0700", dir, info.Mode().Perm())
	}
	return nil
}

func readToken(path string) (string, error) {
	info, err := os.Lstat(path)
	if err != nil {
		return "", err
	}
	switch {
	case !info.Mode().IsRegular() || !ownedByMe(info):
		return "", fmt.Errorf("%s is not a file of this account", path)
	case info.Mode().Perm()&0o077 != 0:
		return "", fmt.Errorf("%s may be read by other accounts (mode %o): run with --new-token", path, info.Mode().Perm())
	}
	raw, err := os.ReadFile(path) // #nosec G304 -- the hub's own token file, checked above
	if err != nil {
		return "", err
	}
	token := strings.TrimSpace(string(raw))
	if !tokenPattern.MatchString(token) {
		return "", fmt.Errorf("%s does not hold a hub token: run with --new-token", path)
	}
	return token, nil
}

// mintToken writes a new token beside path and renames it over path, so a reader never sees half a token.
func mintToken(dir, path string) (string, error) {
	raw := make([]byte, 32)
	if _, err := rand.Read(raw); err != nil {
		return "", err
	}
	token := hex.EncodeToString(raw)
	file, err := os.CreateTemp(dir, ".token-*")
	if err != nil {
		return "", fmt.Errorf("write the token: %w", err)
	}
	defer func() { _ = os.Remove(file.Name()) }()
	if err := file.Chmod(0o600); err != nil {
		_ = file.Close()
		return "", fmt.Errorf("write the token: %w", err)
	}
	if _, err := file.WriteString(token + "\n"); err != nil {
		_ = file.Close()
		return "", fmt.Errorf("write the token: %w", err)
	}
	if err := file.Close(); err != nil {
		return "", fmt.Errorf("write the token: %w", err)
	}
	if err := os.Rename(file.Name(), path); err != nil {
		return "", fmt.Errorf("write the token: %w", err)
	}
	return token, nil
}

func ownedByMe(info fs.FileInfo) bool {
	st, ok := info.Sys().(*syscall.Stat_t)
	return ok && int(st.Uid) == os.Getuid()
}

// ConfigDir is the token's folder: $XDG_CONFIG_HOME/frostline/device-hub, else ~/.config/frostline/device-hub; "" when
// neither names an absolute folder.
func ConfigDir(getenv func(string) string) string {
	base := getenv("XDG_CONFIG_HOME")
	if !filepath.IsAbs(base) {
		home := getenv("HOME")
		if !filepath.IsAbs(home) {
			return ""
		}
		base = filepath.Join(home, ".config")
	}
	return filepath.Join(base, "frostline", "device-hub")
}
