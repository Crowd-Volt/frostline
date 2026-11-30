package model

import (
	"bytes"
	"encoding/json"
	"errors"
	"path/filepath"
	"strings"
	"unique"
)

// GuestPath is a path a host-owned record names to a folder whose bytes a guest or a member authored: a device prefix,
// its frames folder, an app record, an installed app bundle (member-uploaded, though the host put it in its store). The record is the host's, but what the path names is guest data, so the path is opaque here: only
// adapters/guest opens it (archtest guest_paths_test.go), and a guest folder is read through that one door with a
// per-call budget (ruling 36). The zero value names nothing.
// It holds a unique.Handle: equal paths stay equal values (a session record read twice compares equal), and fmt
// prints the handle's pointer, never the path, even through an unexported field (REVIEW-1605 F1).
type GuestPath struct{ path unique.Handle[string] }

// NewGuestPath wraps a recorded path; adapters/guest checks it when it opens it.
func NewGuestPath(p string) GuestPath {
	if p == "" {
		return GuestPath{}
	}
	return GuestPath{path: unique.Make(p)}
}

// Join is the folder named by one plain name below this one: a name with a slash, a dot name or an empty one gives no folder.
func (p GuestPath) Join(name string) GuestPath {
	if p.IsZero() || name == "" || name == "." || name == ".." || strings.Contains(name, "/") {
		return GuestPath{}
	}
	return NewGuestPath(strings.TrimRight(p.path.Value(), "/") + "/" + name)
}

// IsZero says whether the record named no folder (null, absent or empty).
func (p GuestPath) IsZero() bool { return p.path == unique.Handle[string]{} }

// UnsafeGuestPath is the recorded path. Only adapters/guest may call it (archtest): everything else passes the
// GuestPath on.
func (p GuestPath) UnsafeGuestPath() string {
	if p.IsZero() {
		return ""
	}
	return p.path.Value()
}

// UnmarshalJSON reads a JSON string, or null as the zero value.
func (p *GuestPath) UnmarshalJSON(b []byte) error {
	if bytes.Equal(bytes.TrimSpace(b), []byte("null")) {
		*p = GuestPath{}
		return nil
	}
	var s string
	if err := json.Unmarshal(b, &s); err != nil {
		return &InvalidValue{Field: "guest path"}
	}
	*p = NewGuestPath(s)
	return nil
}

// errGuestPathOut is MarshalJSON's refusal: a guest path never leaves as text (REVIEW-1605: re-encoding one was a way
// around UnsafeGuestPath).
var errGuestPathOut = errors.New("a guest path is not encoded") //nolint:gochecknoglobals // a sentinel

// MarshalJSON refuses: nothing writes a host record's guest path back out.
func (GuestPath) MarshalJSON() ([]byte, error) { return nil, errGuestPathOut }

// String and GoString hide the path, so fmt and logs never print it.
func (GuestPath) String() string { return "<guest path>" }

// GoString is String for %#v.
func (GuestPath) GoString() string { return "<guest path>" }

// HostPath is an absolute path to a host-owned folder (the state folder, a control root), cleaned: the only path the
// host's own path-taking helpers open, so a guest path, which is a GuestPath, cannot be handed to them.
type HostPath struct{ path string }

// NewHostPath cleans p (a configured state folder may end in a slash).
func NewHostPath(p string) HostPath { return HostPath{path: filepath.Clean(p)} }

// Path is the cleaned path.
func (p HostPath) Path() string { return p.path }
