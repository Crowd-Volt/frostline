package session

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"unicode"
)

// Client is who an agent session is, for a person: the MCP client its initialize named (clientInfo: "Claude Code", "Codex", and
// its version) and the project the session runs in (the name of the git checkout around its working folder, if any). The client
// names itself, so the fields are text for a person to read, never an identity a check relies on.
type Client struct {
	Name    string `json:"name"`
	Version string `json:"version,omitempty"`
	Project string `json:"project,omitempty"`
}

// The longest name, version and project kept: a client's own words are cut, never refused.
const (
	clientNameMax    = 64
	clientVersionMax = 32
	clientProjectMax = 64
)

// NewClient is a client as its initialize named it: printable text only, cut to length. Ok false for a client that named
// nothing a person can read (no letter or digit), or that names itself as Frostline or as a person's side of the page (host,
// you, person, reviewer): the name shows beside the device as the agent's own claim, never as the box's.
func NewClient(name, version string) (Client, bool) {
	c := Client{Name: printable(name, clientNameMax), Version: printable(version, clientVersionMax)}
	return c, readable(c.Name) && !reserved(c.Name)
}

// Plain is a person's or an agent's free text for one line on a page or in a reply: tabs and line breaks become spaces, every
// other control, format (bidi, zero-width) or blank-looking filler character is dropped, spaces are trimmed, at most n runes.
func Plain(s string, n int) string {
	return printable(strings.Map(func(r rune) rune {
		if r == '\t' || r == '\n' || r == '\r' {
			return ' '
		}
		return r
	}, s), n)
}

// printable is s with every control, invisible or blank-looking character dropped and spaces trimmed, at most n runes.
func printable(s string, n int) string {
	out := []rune{}
	for _, r := range s {
		if len(out) == n {
			break
		}
		if unicode.IsPrint(r) && !filler(r) {
			out = append(out, r)
		}
	}
	return strings.TrimSpace(string(out))
}

// filler is a printable character that shows as blank: Hangul fillers, the blank braille pattern.
func filler(r rune) bool {
	switch r {
	case '\u115f', '\u1160', '\u3164', '\uffa0', '\u2800':
		return true
	}
	return false
}

// readable says whether s has a letter or a digit: a name of marks and symbols only reads as blank.
func readable(s string) bool {
	return strings.IndexFunc(s, func(r rune) bool { return unicode.IsLetter(r) || unicode.IsDigit(r) }) >= 0
}

// reserved says whether a client's name, folded (case, full-width forms, and everything but letters and digits dropped), starts
// with frostline or is a person's side of the page.
func reserved(name string) bool {
	var fold strings.Builder
	for _, r := range name {
		if r >= '\uff01' && r <= '\uff5e' { // full-width ASCII
			r -= 0xfee0
		}
		if unicode.IsLetter(r) || unicode.IsDigit(r) {
			fold.WriteRune(unicode.ToLower(r))
		}
	}
	f := fold.String()
	return strings.HasPrefix(f, "frostline") || f == "host" || f == "you" || f == "person" || f == "reviewer"
}

type clientKey struct{}

// WithClient is ctx carrying the connection's client, for the run that marks the session used (Connection.BeforeRun).
func WithClient(ctx context.Context, c Client) context.Context {
	return context.WithValue(ctx, clientKey{}, c)
}

// ClientOf is the client ctx carries.
func ClientOf(ctx context.Context) (Client, bool) {
	c, ok := ctx.Value(clientKey{}).(Client)
	return c, ok
}

// ProjectOf names the git checkout dir is in: the name of the nearest folder up from dir that holds .git, "" for none.
func ProjectOf(dir string) string {
	for dir != "" {
		if _, err := os.Lstat(filepath.Join(dir, ".git")); err == nil {
			return printable(filepath.Base(dir), clientProjectMax)
		}
		up := filepath.Dir(dir)
		if up == dir {
			return ""
		}
		dir = up
	}
	return ""
}
