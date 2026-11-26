package serve

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"strconv"
	"strings"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
)

// stringList is a repeatable flag.
type stringList []string

func (s *stringList) String() string     { return strings.Join(*s, ",") }
func (s *stringList) Set(v string) error { *s = append(*s, v); return nil }

// TokenCommand runs `frostline serve token create|ls|revoke` on the box, as the member, against the member's own token
// store (a running serve picks the change up within seconds; a revoke cuts live streams within 5 s). It returns the exit
// code: 0 done, 1 the store refused, 2 a bad request.
//
// create prints the secret alone on stdout, once; it is never stored. The scopes are drive (the device verbs), install
// (add/remove apps), forward (a tunnel) and admin (everything the member may do, never pinned to devices).
func TokenCommand(ctx context.Context, args []string, dirs Dirs, now func() time.Time, stdout, stderr io.Writer) int {
	if len(args) == 0 {
		return usage(stderr, "token needs create, ls or revoke")
	}
	if err := dirs.Ensure(); err != nil {
		return fail(stderr, 1, err)
	}
	store := NewTokens(dirs.Config, now)
	switch args[0] {
	case "create":
		return tokenCreate(ctx, args[1:], store, stdout, stderr)
	case "ls":
		if len(args) != 1 {
			return usage(stderr, "token ls takes no arguments")
		}
		list, err := store.List(ctx)
		if err != nil {
			return fail(stderr, 1, err)
		}
		return printJSON(stdout, stderr, list)
	case "revoke":
		if len(args) != 2 {
			return usage(stderr, "token revoke takes one name")
		}
		if err := store.Revoke(ctx, https.TokenName(args[1])); err != nil {
			if errors.Is(err, ErrNoToken) {
				return fail(stderr, 2, err)
			}
			return fail(stderr, 1, err)
		}
		return printJSON(stdout, stderr, map[string]any{"ok": true, "revoked": args[1], "note": "a running serve ends its sessions within 5 s"})
	default:
		return usage(stderr, "token needs create, ls or revoke, not "+args[0])
	}
}

func tokenCreate(ctx context.Context, args []string, store *Tokens, stdout, stderr io.Writer) int {
	fs := flag.NewFlagSet("token create", flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	name := fs.String("name", "", "token name")
	scope := fs.String("scope", "", "comma-separated scopes: drive, install, forward, admin")
	ttl := fs.String("ttl", "", "lifetime, e.g. 8h or 30d (default 30d, at most 365d)")
	var devices stringList
	fs.Var(&devices, "device", "pin the token to a device (repeatable)")
	agent := fs.Bool("agent-device", false, "")
	if err := fs.Parse(args); err != nil || fs.NArg() != 0 {
		return usage(stderr, "token create takes --name NAME --scope SCOPES [--device D]... [--ttl 30d]")
	}
	if *agent {
		return usage(stderr, "--agent-device was removed: make a drive token pinned to the device (--scope drive --device D --ttl 8h)")
	}
	if *name == "" || *scope == "" {
		return usage(stderr, "token create needs --name and --scope")
	}
	var scopes []https.Scope
	for _, s := range strings.Split(*scope, ",") {
		switch s {
		case "":
		case "build":
			return usage(stderr, "there is no build scope: a build runs the project's own code as this account, so it needs admin")
		default:
			scopes = append(scopes, https.Scope(s))
		}
	}
	lifetime, err := parseTTL(*ttl)
	if err != nil {
		return usage(stderr, err.Error())
	}
	ds := make([]wire.DeviceID, len(devices))
	for i, d := range devices {
		ds[i] = wire.DeviceID(d)
	}
	secret, info, err := store.Create(ctx, CreateRequest{Name: https.TokenName(*name), Scopes: scopes, Devices: ds, TTL: lifetime})
	if err != nil {
		if errors.Is(err, ErrTokenRequest) {
			return fail(stderr, 2, err)
		}
		return fail(stderr, 1, err)
	}
	_, _ = fmt.Fprintln(stdout, secret)
	_, _ = fmt.Fprintf(stderr, "token %s: scopes %s, expires %s (shown once; revoke with: frostline serve token revoke %s)\n", info.Name,
		joinScopes(info.Scopes), time.Unix(info.Expires, 0).UTC().Format(time.RFC3339), info.Name)
	return 0
}

// parseTTL reads "90m", "8h", "30d" or a bare number of seconds; empty is the default lifetime.
func parseTTL(s string) (time.Duration, error) {
	if s == "" {
		return 0, nil
	}
	unit := time.Second
	switch s[len(s)-1] {
	case 'm':
		unit = time.Minute
	case 'h':
		unit = time.Hour
	case 'd':
		unit = 24 * time.Hour
	case 's':
	default:
		if s[len(s)-1] < '0' || s[len(s)-1] > '9' {
			return 0, fmt.Errorf("--ttl %q: use a number with s, m, h or d", s)
		}
		s += "s"
	}
	n, err := strconv.Atoi(s[:len(s)-1])
	if err != nil || n <= 0 {
		return 0, fmt.Errorf("--ttl %q: use a positive number with s, m, h or d", s[:len(s)-1])
	}
	if time.Duration(n) > MaxTokenTTL/unit {
		return 0, fmt.Errorf("--ttl %q is over the longest lifetime, %d days", s[:len(s)-1], int(MaxTokenTTL/(24*time.Hour)))
	}
	return time.Duration(n) * unit, nil
}

func joinScopes(s []https.Scope) string {
	names := make([]string, len(s))
	for i, v := range s {
		names[i] = string(v)
	}
	return strings.Join(names, ",")
}

func printJSON(stdout, stderr io.Writer, v any) int {
	enc := json.NewEncoder(stdout)
	enc.SetIndent("", " ")
	if err := enc.Encode(v); err != nil {
		return fail(stderr, 1, err)
	}
	return 0
}

func usage(stderr io.Writer, msg string) int {
	_, _ = fmt.Fprintln(stderr, "frostline serve:", msg)
	return 2
}

func fail(stderr io.Writer, code int, err error) int {
	_, _ = fmt.Fprintln(stderr, "frostline serve:", err)
	return code
}
