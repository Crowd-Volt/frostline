package serve

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"syscall"
	"time"

	"frostline/api/https"
	"frostline/internal/strictjson"
	"frostline/ports"
)

// The tokens.json of a kit from before the SQLite token store (4.38.x and older), imported once when the store opens.
//
// The import is a REPLACE, not a merge: a tokens.json is only there when a kit that does not know the table wrote it, either
// because this account's tokens were never imported, or because the kit was rolled back and a token made under it since. The
// older kit never saw the table's rows, so the file is the whole truth then, and a token that is in the table but not in the
// file stays gone (fail closed: a revoke the older kit made, or a token it never held). The file is removed after the rows
// commit; if it cannot be removed the store does not open, so a stale file is never imported over newer rows.
//
// A rollback to an older kit does not carry the tokens along: that kit reads tokens.json, finds none and refuses every token (fail
// closed), so a member re-creates theirs with the older kit's `serve token create`; the next upgrade replaces the rows with whatever
// that kit left. Delete this file and its tests once no supported kit (alpha-4.38.x) writes tokens.json.

const (
	legacyTokensFile = "tokens.json"
	legacyTokensTemp = ".tokens.json.tmp" // #nosec G101 -- a file name, not a credential
	maxTokenFile     = 1 << 20
)

type legacyTokenFile struct {
	Tokens map[string]TokenInfo `json:"tokens"` // sha256 hex of the secret → token
	V      int                  `json:"v"`
}

// importLegacyTokens moves dir/tokens.json into store, under an exclusive lock on dir (every opener takes it, so two
// processes never import the same file twice around a token made between them).
func importLegacyTokens(ctx context.Context, dir string, store ports.ServeTokenBook) error {
	root, err := os.OpenRoot(dir)
	if err != nil {
		return fmt.Errorf("serve: %w", err)
	}
	defer func() { _ = root.Close() }()
	lock, err := root.Open(".")
	if err != nil {
		return fmt.Errorf("serve: %w", err)
	}
	defer func() { _ = lock.Close() }() // closing releases the lock
	if lerr := flock(ctx, lock); lerr != nil {
		return lerr
	}
	if rerr := root.Remove(legacyTokensTemp); rerr != nil && !errors.Is(rerr, fs.ErrNotExist) {
		return fmt.Errorf("serve: remove %s: %w", legacyTokensTemp, rerr)
	}
	file, err := readLegacyTokens(root)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	rows := make([]ports.ServeToken, 0, len(file.Tokens))
	for digest, info := range file.Tokens {
		row := ports.ServeToken{Digest: digest, Name: string(info.Name), Created: info.Created, Expires: info.Expires}
		for _, s := range info.Scopes {
			row.Scopes = append(row.Scopes, string(s))
		}
		for _, d := range info.Devices {
			row.Devices = append(row.Devices, string(d))
		}
		if cerr := checkRow(&row); cerr != nil { // the rules a new token is held to: nothing a hand edit made becomes a grant
			return cerr
		}
		rows = append(rows, row)
	}
	if err = store.ReplaceServeTokens(ctx, rows); err != nil {
		return fmt.Errorf("%w: %s: %w", ErrTokenFile, legacyTokensFile, err)
	}
	if err = root.Remove(legacyTokensFile); err != nil {
		return fmt.Errorf("%w: its tokens are imported but %s cannot be removed (remove it by hand): %w", ErrTokenFile, legacyTokensFile, err)
	}
	return nil
}

// readLegacyTokens opens tokens.json without following a symlink or blocking on a FIFO, checks the descriptor's owner and
// mode, and parses it strictly.
func readLegacyTokens(root *os.Root) (legacyTokenFile, error) {
	// os.Root follows a relative symlink that stays inside the directory even with O_NOFOLLOW, so check the name first;
	// only this account can change the 0700 directory between the check and the open.
	if link, lerr := root.Lstat(legacyTokensFile); lerr == nil && !link.Mode().IsRegular() {
		return legacyTokenFile{}, fmt.Errorf("%w: %s is not a regular file", ErrTokenFile, legacyTokensFile)
	}
	f, err := root.OpenFile(legacyTokensFile, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return legacyTokenFile{}, err //nolint:wrapcheck // callers test for fs.ErrNotExist
		}
		return legacyTokenFile{}, fmt.Errorf("%w: %w", ErrTokenFile, err)
	}
	defer func() { _ = f.Close() }()
	info, err := f.Stat()
	if err != nil {
		return legacyTokenFile{}, fmt.Errorf("serve: %w", err)
	}
	if perr := privateInfo(legacyTokensFile, info, false); perr != nil {
		return legacyTokenFile{}, perr
	}
	if info.Size() > maxTokenFile {
		return legacyTokenFile{}, fmt.Errorf("%w: %s is too large", ErrTokenFile, legacyTokensFile)
	}
	data := make([]byte, info.Size())
	if _, err = f.ReadAt(data, 0); err != nil {
		return legacyTokenFile{}, fmt.Errorf("serve: read %s: %w", legacyTokensFile, err)
	}
	var file legacyTokenFile
	if err = strictjson.Validate(data); err != nil {
		return legacyTokenFile{}, fmt.Errorf("%w: %w", ErrTokenFile, err)
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if err = decoder.Decode(&file); err != nil || file.V != 1 || file.Tokens == nil || !validLegacyFile(&file) {
		return legacyTokenFile{}, fmt.Errorf("%w: %s", ErrTokenFile, legacyTokensFile)
	}
	return file, nil
}

func validLegacyFile(file *legacyTokenFile) bool {
	names := map[https.TokenName]bool{}
	for digest, info := range file.Tokens {
		raw, err := hex.DecodeString(digest)
		if err != nil || len(raw) != sha256.Size || hex.EncodeToString(raw) != digest || names[info.Name] ||
			!tokenName.MatchString(string(info.Name)) || len(info.Scopes) == 0 || info.Expires <= info.Created {
			return false
		}
		names[info.Name] = true
		for _, s := range info.Scopes {
			if !validScope(s) {
				return false
			}
		}
		for _, d := range info.Devices {
			if !deviceRe.MatchString(string(d)) {
				return false
			}
		}
	}
	return len(file.Tokens) <= maxTokens
}

// flock takes the directory lock, polling so a holder that hangs cannot outlive ctx.
func flock(ctx context.Context, dir *os.File) error {
	raw, err := dir.SyscallConn()
	if err != nil {
		return fmt.Errorf("serve: lock: %w", err)
	}
	for {
		var lerr error
		if err := raw.Control(func(fd uintptr) {
			lerr = syscall.Flock(int(fd), syscall.LOCK_EX|syscall.LOCK_NB) //nolint:gosec // G115: a descriptor
		}); err != nil {
			return fmt.Errorf("serve: lock: %w", err)
		}
		if lerr == nil {
			return nil
		}
		if !errors.Is(lerr, syscall.EWOULDBLOCK) && !errors.Is(lerr, syscall.EINTR) {
			return fmt.Errorf("serve: lock: %w", lerr)
		}
		select {
		case <-ctx.Done():
			return fmt.Errorf("serve: lock: %w", ctx.Err())
		case <-time.After(20 * time.Millisecond):
		}
	}
}
