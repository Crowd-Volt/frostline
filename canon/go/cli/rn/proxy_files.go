package rn

import (
	"os"
	"syscall"
)

// openPrivate is the Python private_file opener: the front's log, events, ready and prewarm files are opened without
// following a link and without blocking on a FIFO, and must be regular files owned by the caller with one link; a file
// opened for writing is set to 0600 and a truncating open truncates only after those checks.
func openPrivate(path string, flag int) (*os.File, error) {
	f, err := os.OpenFile(path, (flag&^os.O_TRUNC)|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0o600) // #nosec G304 -- the caller's own front file, checked below
	if err != nil {
		return nil, err
	}
	info, err := f.Stat()
	if err != nil {
		_ = f.Close()
		return nil, err
	}
	owner, known := info.Sys().(*syscall.Stat_t)
	if !info.Mode().IsRegular() || !known || int(owner.Uid) != os.Geteuid() || uint64(owner.Nlink) != 1 {
		_ = f.Close()
		return nil, &os.PathError{Op: "open", Path: path, Err: errPrivateFile}
	}
	if flag&os.O_WRONLY != 0 {
		if err := f.Chmod(0o600); err != nil {
			_ = f.Close()
			return nil, err
		}
	}
	if flag&os.O_TRUNC != 0 {
		if err := f.Truncate(0); err != nil {
			_ = f.Close()
			return nil, err
		}
	}
	return f, nil
}

// appendPrivate is open(path, 'a', opener=private_file).write(data).
func appendPrivate(path string, data []byte) error {
	f, err := openPrivate(path, os.O_WRONLY|os.O_CREATE|os.O_APPEND)
	if err != nil {
		return err
	}
	_, err = f.Write(data)
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	return err
}

// replacePrivate writes path+".tmp" through the private opener and renames it over path.
func replacePrivate(path string, data []byte) error {
	f, err := openPrivate(path+".tmp", os.O_WRONLY|os.O_CREATE|os.O_TRUNC)
	if err != nil {
		return err
	}
	_, err = f.Write(data)
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		return err
	}
	return os.Rename(path+".tmp", path)
}
