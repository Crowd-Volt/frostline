package hostfacts

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"testing"

	"frostline/internal/netprobe"
)

func TestProbeFilesRefuseAnAdministratorListNobodyRootOwns(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	list := filepath.Join(dir, "probe-origins")
	if err := os.WriteFile(list, []byte("http://10.1.2.3:8080\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if os.Getuid() != 0 {
		// the folder and the file belong to this account, not to root: the list is not the administrator's
		if got := (&ProbeFiles{AdminFile: list}).AdminOrigins(t.Context()); len(got) != 0 {
			t.Fatalf("a list this account wrote was read: %v", got)
		}
	}
	link := filepath.Join(dir, "linked")
	if err := os.Symlink(list, link); err != nil {
		t.Fatal(err)
	}
	if got := (&ProbeFiles{AdminFile: link}).AdminOrigins(t.Context()); len(got) != 0 {
		t.Fatalf("a link was followed: %v", got)
	}
	if got := (&ProbeFiles{AdminFile: filepath.Join(dir, "absent")}).AdminOrigins(t.Context()); len(got) != 0 {
		t.Fatalf("a missing list listed %v", got)
	}
}

// REVIEW-1794 N1: a box that cannot read its own addresses fails closed.
func TestOwnTailnetFailsClosedOnAnUnreadableOrBrokenFile(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	write := func(name, text string) string {
		path := filepath.Join(dir, name)
		if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		return path
	}
	trie := write("fib", "        |-- 100.101.102.103\n           /32 host LOCAL\n")
	v6 := write("inet6", "fd7a115ca1e0ab12000000000000abcd 04 80 00 80 tailscale0\n")
	got, err := (&ProbeFiles{Fib: trie, Inet6: v6}).OwnTailnet(t.Context())
	if err != nil || !slices.Equal(got, []string{"100.101.102.103", "fd7a:115c:a1e0:ab12::abcd"}) {
		t.Fatalf("own addresses = %v, %v", got, err)
	}
	if got, err = (&ProbeFiles{Fib: trie, Inet6: filepath.Join(dir, "no-ipv6")}).OwnTailnet(t.Context()); err != nil || !slices.Equal(got, []string{"100.101.102.103"}) {
		t.Fatalf("a kernel with no IPv6: %v, %v", got, err)
	}
	for name, files := range map[string]ProbeFiles{
		"no fib_trie":         {Fib: filepath.Join(dir, "no-fib"), Inet6: v6},
		"a folder for fib":    {Fib: dir, Inet6: v6},
		"a folder for inet6":  {Fib: trie, Inet6: dir},
		"a broken fib line":   {Fib: write("badfib", "        |-- 100.101.zzz\n           /32 host LOCAL\n"), Inet6: v6},
		"a broken inet6 line": {Fib: trie, Inet6: write("badv6", "fd7a115c 04 80 00 80 tailscale0\n")},
	} {
		if got, err = files.OwnTailnet(t.Context()); !errors.Is(err, netprobe.ErrOwnAddresses) || got != nil {
			t.Errorf("%s: %v, %v; want ErrOwnAddresses and no list", name, got, err)
		}
	}
}

func TestTailKeepsTheEndOfALogWithoutItsCutLine(t *testing.T) {
	t.Parallel()
	body := []byte("first line\nsecond line\nthird line\n")
	file := memLog(body)
	got, err := tail(file, int64(len("ond line\nthird line\n")))
	if err != nil || string(got) != "third line\n" {
		t.Fatalf("tail = %q, %v", got, err)
	}
	if got, err = tail(file, 1<<20); err != nil || !bytes.Equal(got, body) {
		t.Fatalf("a log within the limit is read whole: %q, %v", got, err)
	}
}

type memLog []byte

func (m memLog) ReadAt(p []byte, off int64) (int, error) { return copy(p, m[off:]), nil }
func (m memLog) Close() error                            { return nil }
func (m memLog) Size() int64                             { return int64(len(m)) }
func (m memLog) Identity() (device, inode uint64)        { return 0, 0 }
