package rn

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"net"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"testing"
)

func TestProxyDechunkNeedsCompleteFraming(t *testing.T) {
	cases := []struct {
		name, body, want string
		ok               bool
	}{
		{"complete", "5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n", "hello world", true},
		{"extension and trailers", "5;x=1\r\nhello\r\n0\r\nX-Trailer: 1\r\n\r\n", "hello", true},
		{"hex prefix", "0x5\r\nhello\r\n0\r\n\r\n", "hello", true},
		{"empty", "0\r\n\r\n", "", true},
		{"no terminator", "5\r\nhello\r\n", "", false},
		{"no trailer blank line", "5\r\nhello\r\n0\r\n", "", false},
		{"trailing bytes", "5\r\nhello\r\n0\r\n\r\nextra", "", false},
		{"missing chunk crlf", "5\r\nhelloX\r\n0\r\n\r\n", "", false},
		{"short chunk", "9\r\nhello\r\n0\r\n\r\n", "", false},
		{"negative size", "-1\r\nx\r\n0\r\n\r\n", "", false},
		{"not hex", "zz\r\nx\r\n0\r\n\r\n", "", false},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			got, ok := dechunk([]byte(c.body))
			if ok != c.ok || (ok && string(got) != c.want) {
				t.Fatalf("dechunk(%q) = %q, %v; want %q, %v", c.body, got, ok, c.want, c.ok)
			}
		})
	}
}

func TestProxyMetroErrorTextKeepsMetroSentence(t *testing.T) {
	cases := []struct{ body, want string }{
		{"--boundary\r\n{\"type\":\"TransformError\",\"message\":\"\\u001b[31mSyntax\\u001b[0m   error\\n\\ncode frame\"}\r\n--boundary--", "TransformError: Syntax error"},
		{`{"message":"Unable to resolve module ./x"}`, "Unable to resolve module ./x"},
		{"  plain   text\nanswer  ", "plain text answer"},
		// longer than 8 KB, with the stack behind the sentence (MEASURED 2026-12-24, Expo SDK 58: 8,534 bytes)
		{`{"type":"UnableToResolveError","message":"Unable to resolve module ../ui/shape from /p/SignIn.tsx: \n\nNone of these files exist:","stack":"` +
			strings.Repeat("at resolve (/p/node_modules/metro/src/x.js:1:1) ", 200) + `"}`, "Unable to resolve module ../ui/shape from /p/SignIn.tsx:"},
		{`{"nomessage":1} after`, `{"nomessage":1} after`},
	}
	for _, c := range cases {
		if got := metroErrorText([]byte(c.body)); got != c.want {
			t.Errorf("metroErrorText(%q) = %q, want %q", c.body, got, c.want)
		}
	}
}

func TestProxyDumpsIsPythonJSON(t *testing.T) {
	inner := newOdict(kv{k: "dev", v: "true"})
	doc := newOdict(kv{k: "state", v: "done"}, kv{k: "seconds", v: pyFloat(600)}, kv{k: "at", v: pyRound(1732812345.12349, 3)},
		kv{k: "text", v: "é\"\n<"}, kv{k: "none", v: nil}, kv{k: "n", v: 3}, kv{k: "variant", v: inner}, kv{k: "list", v: []any{json.Number("1.50"), true}})
	doc.set("state", "failed") // a later set keeps the first position
	want := `{"state": "failed", "seconds": 600.0, "at": 1732812345.123, "text": "\u00e9\"\n<", "none": null, "n": 3, "variant": {"dev": "true"}, "list": [1.5, true]}`
	if got := dumps(doc); got != want {
		t.Fatalf("dumps = %s\nwant    %s", got, want)
	}
	for f, want := range map[float64]string{0: "0.0", 0.5: "0.5", 1e16: "1e+16", 1.5e-5: "1.5e-05", 123.4: "123.4"} {
		if got := floatRepr(f); got != want {
			t.Errorf("floatRepr(%v) = %s, want %s", f, got, want)
		}
	}
	if got := pyG(600); got != "600" {
		t.Errorf("pyG(600) = %s", got)
	}
}

func TestProxyLoadsKeepsOrderAndRefusesExtraData(t *testing.T) {
	v, err := loads(` {"b": 1, "a": {"y": 2, "x": 3}} `)
	if err != nil {
		t.Fatal(err)
	}
	if got := dumps(v); got != `{"b": 1, "a": {"y": 2, "x": 3}}` {
		t.Fatalf("order lost: %s", got)
	}
	if _, err := loads(`{"a": 1} {"b": 2}`); err == nil {
		t.Fatal("extra data was accepted")
	}
}

func TestProxyPyIntIsPythonInt(t *testing.T) {
	cases := []struct {
		in   string
		base int
		want int64
		ok   bool
	}{
		{"200", 10, 200, true}, {" 42 ", 10, 42, true}, {"1_000", 10, 1000, true}, {"+7", 10, 7, true},
		{"_1", 10, 0, false}, {"1__0", 10, 0, false}, {"", 10, 0, false}, {"0x1a", 16, 26, true}, {"0x_1a", 16, 26, true},
		{"1A", 16, 26, true}, {"0x", 16, 0, false}, {"0x1a", 10, 0, false},
	}
	for _, c := range cases {
		got, ok := pyInt([]byte(c.in), c.base)
		if ok != c.ok || got != c.want {
			t.Errorf("pyInt(%q, %d) = %d, %v; want %d, %v", c.in, c.base, got, ok, c.want, c.ok)
		}
	}
}

func TestProxyErrorTextIsPythonOSError(t *testing.T) {
	refused := &net.OpError{Op: "dial", Net: "tcp", Err: os.NewSyscallError("connect", syscall.ECONNREFUSED)}
	if got := strerror(refused); got != "Connection refused" {
		t.Errorf("strerror = %q", got)
	}
	if got := errString(refused); got != "[Errno "+strconv.Itoa(int(syscall.ECONNREFUSED))+"] Connection refused" {
		t.Errorf("errString = %q", got)
	}
	if got := errString(errPackagerOwner); got != "[Errno "+strconv.Itoa(int(syscall.EACCES))+"] the local packager must belong to your Unix account" {
		t.Errorf("errString(owner) = %q", got)
	}
	if got := strerror(os.ErrDeadlineExceeded); got != "timed out" || !isTimeout(os.ErrDeadlineExceeded) {
		t.Errorf("timeout text = %q", got)
	}
}

func TestProxyPrivateFilesRefuseLinksAndTightenMode(t *testing.T) {
	dir := t.TempDir()
	plainFile := filepath.Join(dir, "front.log")
	err := os.WriteFile(plainFile, []byte("x\n"), 0o644) //nolint:gosec // G306: the test starts from a wider mode on purpose
	if err != nil {
		t.Fatal(err)
	}
	if err = appendPrivate(plainFile, []byte("y\n")); err != nil {
		t.Fatal(err)
	}
	info, err := os.Stat(plainFile)
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("mode after append = %v, %v", info.Mode(), err)
	}
	link := filepath.Join(dir, "link")
	if err := os.Symlink(plainFile, link); err != nil {
		t.Fatal(err)
	}
	if err := appendPrivate(link, []byte("z")); err == nil {
		t.Fatal("a symbolic link was followed")
	}
	hard := filepath.Join(dir, "hard")
	if err := os.Link(plainFile, hard); err != nil {
		t.Fatal(err)
	}
	if err := appendPrivate(hard, []byte("z")); !errors.Is(err, errPrivateFile) {
		t.Fatalf("a second link was accepted: %v", err)
	}
	if err := os.Remove(hard); err != nil {
		t.Fatal(err)
	}
	if err := replacePrivate(plainFile, []byte("new\n")); err != nil {
		t.Fatal(err)
	}
	if data := pxRead(t, plainFile); data != "new\n" {
		t.Fatalf("replace wrote %q", data)
	}
	if err := os.Mkdir(filepath.Join(dir, "d"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := appendPrivate(filepath.Join(dir, "d"), []byte("z")); err == nil {
		t.Fatal("a directory was accepted")
	}
}

func TestProxyParseDiagReadsUIDInodeAndCgroup(t *testing.T) {
	msg := make([]byte, 16+72+12)
	ne := binary.NativeEndian
	ne.PutUint32(msg[0:], 16+72+12)
	ne.PutUint16(msg[4:], sockDiagByFamily)
	ne.PutUint32(msg[16+64:], 1234)
	ne.PutUint32(msg[16+68:], 99)
	ne.PutUint16(msg[88:], 12)
	ne.PutUint16(msg[90:], inetDiagCgroupID)
	ne.PutUint64(msg[92:], 7777)
	got, ok := ParseDiag(msg)
	if !ok || got.UID != 1234 || got.Inode != 99 || got.CgroupID == nil || *got.CgroupID != 7777 {
		t.Fatalf("ParseDiag = %+v, %v", got, ok)
	}
	ne.PutUint16(msg[4:], 3)
	if _, ok := ParseDiag(msg); ok {
		t.Fatal("a non-diag message parsed")
	}
	if _, ok := ParseDiag(msg[:40]); ok {
		t.Fatal("a short message parsed")
	}
}

func TestProxyPeerSocketNamesThisAccount(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("sock_diag is Linux only")
	}
	ln := pxListen(t)
	accepted := make(chan net.Conn, 1)
	go func() {
		c, aerr := ln.Accept()
		if aerr == nil {
			accepted <- c
		}
		close(accepted)
	}()
	var d net.Dialer
	c, err := d.DialContext(context.Background(), "tcp", ln.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = c.Close() }()
	if s := <-accepted; s != nil {
		defer func() { _ = s.Close() }()
	}
	peer, ok := PeerSocket(c, 0)
	if !ok {
		t.Fatal("the kernel did not answer sock_diag for a loopback connection")
	}
	if int(peer.UID) != os.Getuid() || peer.Inode == 0 {
		t.Fatalf("peer = %+v, want uid %d", peer, os.Getuid())
	}
}
