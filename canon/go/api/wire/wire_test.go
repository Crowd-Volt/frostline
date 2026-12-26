//go:build linux

package wire

import (
	"bytes"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

func sampleCall() Call {
	return Call{V: 1, ID: "c1", Verb: "tap", Args: json.RawMessage(`{"x":10,"y":20}`), Device: "a-1",
		DeadlineMS: 5000, Reply: ReplyText, Output: OutputHuman, TTY: TTY{Stdout: true, Cols: 120},
		Env: map[string]string{"FROSTLINE_OUTPUT": "json"}, Cwd: "/home/x", FDs: []FDSpec{}}
}

func allFrames() []Frame {
	return []Frame{
		sampleCall(),
		Stdin{B64: []byte("hi\x00\xff")}, StdinEOF{}, Cancel{Reason: "sigint"},
		Accepted{Call: "k-1"}, Out{B64: []byte("café\n")}, Err{B64: []byte{}},
		Event{Kind: "up.progress", Data: json.RawMessage(`{"step":"boot","n":1}`)}, Event{Kind: "tick"},
		Artifact{Name: "shot.png", Kind: ArtifactFile, Size: 10, Mode: 0o644}, Chunk{B64: []byte("x")},
		Exit{Code: 0, Result: json.RawMessage(`{"ok":true}`), Timing: Timing{DispatchNS: 5, DeviceNS: 7}},
		Exit{Code: 3, Error: &Error{Code: CodeOutcomeUnknown, Message: "lost — reply", Phase: "inject",
			Effect: EffectUnknown, Data: json.RawMessage(`{"receipt":"r1"}`)}},
	}
}

func dirOf(f Frame) Direction { return table[f.Type()].dir }

func TestFramesRoundTrip(t *testing.T) {
	for _, f := range allFrames() {
		buf, err := AppendFrame([]byte{}, f)
		if err != nil {
			t.Fatalf("%T: %v", f, err)
		}
		for _, c := range buf[4:] {
			if c >= 0x80 {
				t.Fatalf("%T: non-ASCII byte in %s", f, buf[4:])
			}
		}
		got, err := ReadFrame(bytes.NewReader(buf), dirOf(f), f.Type() == TCall)
		if err != nil {
			t.Fatalf("%T: %v (%s)", f, err, buf[4:])
		}
		if !reflect.DeepEqual(normalize(got), normalize(f)) {
			t.Fatalf("round trip changed %T:\n got %#v\nwant %#v", f, got, f)
		}
	}
}

func normalize(f Frame) Frame {
	switch v := f.(type) {
	case Out:
		if v.B64 == nil {
			v.B64 = []byte{}
		}
		return v
	case Err:
		if v.B64 == nil {
			v.B64 = []byte{}
		}
		return v
	default:
		return f
	}
}

func TestEncodingIsPythonShaped(t *testing.T) {
	got, err := Encode(Out{B64: []byte("a")})
	if err != nil || string(got) != `{"t":"out","b64":"YQ=="}` {
		t.Fatalf("%s %v", got, err)
	}
	got, _ = Encode(Exit{Code: 1, Error: &Error{Code: CodeDenied, Message: "é<>&\U0001F600"}})
	want := `{"t":"exit","error":{"code":"denied","message":"\u00e9<>&\ud83d\ude00"},"timing":{"dispatch_ns":0,"device_ns":0},"code":1}`
	if string(got) != want {
		t.Fatalf("got  %s\nwant %s", got, want)
	}
	got, _ = Encode(StdinEOF{})
	if string(got) != `{"t":"stdin_eof"}` {
		t.Fatalf("%s", got)
	}
}

type vectorFile struct {
	Vectors []struct {
		Name      string `json:"name"`
		Frame     string `json:"frame"`
		Python    bool   `json:"python"`
		Go        bool   `json:"go"`
		Roundtrip bool   `json:"roundtrip"`
		Cap       int    `json:"cap"`
	} `json:"vectors"`
}

// The ctrl_sock vectors are frames the Python control-socket codec wrote or judged before it was deleted (they stay as fixtures). The Go
// codec accepts and refuses the same payloads, except lone surrogates, which it refuses on purpose, and re-encodes what
// Python encoded to the same bytes.
func TestCtrlSockVectors(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("testdata", "ctrl_sock_vectors.json"))
	if err != nil {
		t.Fatal(err)
	}
	var vf vectorFile
	if err := json.Unmarshal(raw, &vf); err != nil {
		t.Fatal(err)
	}
	if len(vf.Vectors) < 30 {
		t.Fatalf("only %d vectors", len(vf.Vectors))
	}
	for _, v := range vf.Vectors {
		frame, err := hex.DecodeString(v.Frame)
		if err != nil || len(frame) < 4 {
			t.Fatalf("%s: bad vector", v.Name)
		}
		n := binary.BigEndian.Uint32(frame[:4])
		limit := MaxFrame
		if v.Cap != 0 {
			limit = v.Cap
		}
		ok := n > 0 && int(n) <= limit && int(n) == len(frame)-4 && Validate(frame[4:]) == nil
		if ok != v.Go {
			t.Errorf("%s: go accepts=%v, want %v (python %v)", v.Name, ok, v.Go, v.Python)
		}
		if v.Roundtrip {
			dec := json.NewDecoder(bytes.NewReader(frame[4:]))
			dec.UseNumber()
			var value any
			if err := dec.Decode(&value); err != nil {
				t.Fatal(err)
			}
			var body bytes.Buffer
			enc := json.NewEncoder(&body)
			enc.SetEscapeHTML(false)
			check(t, enc.Encode(value))
			again := asciiEscape([]byte{}, bytes.TrimSuffix(body.Bytes(), []byte("\n")))
			if !bytes.Equal(again, frame[4:]) {
				t.Errorf("%s: re-encoded\n got %s\nwant %s", v.Name, again, frame[4:])
			}
		}
	}
}

func payloadOf(t *testing.T, f Frame) []byte {
	b, err := Encode(f)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func TestDecodeRefusals(t *testing.T) {
	call := string(payloadOf(t, sampleCall()))
	cases := []struct {
		name    string
		payload string
		dir     Direction
	}{
		{"unknown member", strings.Replace(call, `"cwd"`, `"user":"root","cwd"`, 1), FromClient},
		{"identity field", strings.Replace(call, `"cwd"`, `"uid":0,"cwd"`, 1), FromClient},
		{"case-variant member", strings.Replace(call, `"verb"`, `"Verb"`, 1), FromClient},
		{"duplicate member", strings.Replace(call, `"verb":"tap"`, `"verb":"tap","verb":"down"`, 1), FromClient},
		{"null member", strings.Replace(call, `"device":"a-1"`, `"device":null`, 1), FromClient},
		{"missing member", strings.Replace(call, `"reply":"text",`, ``, 1), FromClient},
		{"nested unknown member", strings.Replace(call, `"cols":120`, `"cols":120,"rows":1`, 1), FromClient},
		{"nested missing member", strings.Replace(call, `"stdout":true,`, ``, 1), FromClient},
		{"fd unknown member", strings.Replace(call, `"fds":[]`, `"fds":[{"name":"a","kind":"in-file","mode":1}]`, 1), FromClient},
		{"fd out kind", strings.Replace(call, `"fds":[]`, `"fds":[{"name":"a","kind":"out-file"}]`, 1), FromClient},
		{"fd duplicate name", strings.Replace(call, `"fds":[]`, `"fds":[{"name":"a","kind":"in-file"},{"name":"a","kind":"in-dir"}]`, 1), FromClient},
		{"wrong version", strings.Replace(call, `"v":1`, `"v":2`, 1), FromClient},
		{"string version", strings.Replace(call, `"v":1`, `"v":"1"`, 1), FromClient},
		{"float int", strings.Replace(call, `"deadline_ms":5000`, `"deadline_ms":5000.5`, 1), FromClient},
		{"negative deadline", strings.Replace(call, `"deadline_ms":5000`, `"deadline_ms":-1`, 1), FromClient},
		{"bad verb", strings.Replace(call, `"verb":"tap"`, `"verb":"tap;rm"`, 1), FromClient},
		{"args not object", strings.Replace(call, `"args":{"x":10,"y":20}`, `"args":[1]`, 1), FromClient},
		{"args dup key", strings.Replace(call, `"args":{"x":10,"y":20}`, `"args":{"x":1,"x":2}`, 1), FromClient},
		{"args NaN", strings.Replace(call, `"args":{"x":10,"y":20}`, `"args":{"x":NaN}`, 1), FromClient},
		{"lowercase env key", strings.Replace(call, `"FROSTLINE_OUTPUT"`, `"path"`, 1), FromClient},
		{"env NUL", strings.Replace(call, `"json"}`, `"a\u0000b"}`, 1), FromClient},
		{"env non-string", strings.Replace(call, `"json"}`, `1}`, 1), FromClient},
		{"relative cwd", strings.Replace(call, `"/home/x"`, `"home"`, 1), FromClient},
		{"solo with a device", strings.Replace(call, `"cwd"`, `"solo":true,"cwd"`, 1), FromClient},
		{"server frame from client", `{"t":"exit","code":0,"timing":{"dispatch_ns":0,"device_ns":0}}`, FromClient},
		{"client frame from server", `{"t":"stdin","b64":""}`, FromServer},
		{"unknown type", `{"t":"exec","argv":["sh"]}`, FromClient},
		{"no type", `{"b64":""}`, FromClient},
		{"type not string", `{"t":1}`, FromClient},
		{"array", `[]`, FromClient},
		{"unknown error code", `{"t":"exit","code":1,"error":{"code":"oops","message":""},"timing":{"dispatch_ns":0,"device_ns":0}}`, FromServer},
		{"exit code range", `{"t":"exit","code":256,"timing":{"dispatch_ns":0,"device_ns":0}}`, FromServer},
		{"artifact path name", `{"t":"artifact","name":"../x","kind":"out-file","size":1,"mode":420}`, FromServer},
		{"artifact setuid mode", `{"t":"artifact","name":"x","kind":"out-file","size":1,"mode":2541}`, FromServer},
		{"bad base64", `{"t":"out","b64":"%%%"}`, FromServer},
		{"parked digest not hex", `{"t":"artifact","name":"x","kind":"out-file","out":"XYZ","size":5242880,"mode":420}`, FromServer},
		{"parked digest upper case", `{"t":"artifact","name":"x","kind":"out-file","out":"` + strings.Repeat("AB", 32) + `","size":5242880,"mode":420}`, FromServer},
		{"parked below the inline limit", `{"t":"artifact","name":"x","kind":"out-file","out":` + `"abababababababababababababababababababababababababababababababab"` + `,"size":4194304,"mode":420}`, FromServer},
		{"parked out is not a string", `{"t":"artifact","name":"x","kind":"out-file","out":1,"size":5242880,"mode":420}`, FromServer},
	}
	for _, c := range cases {
		if _, err := Decode(c.dir, []byte(c.payload)); !errors.Is(err, ErrProtocol) {
			t.Errorf("%s: want a protocol refusal, got %v\n%s", c.name, err, c.payload)
		}
	}
	if _, err := Decode(FromClient, []byte(call)); err != nil {
		t.Fatalf("control: %v", err)
	}
	solo := strings.Replace(strings.Replace(call, `"device":"a-1",`, ``, 1), `"cwd"`, `"solo":true,"cwd"`, 1)
	decoded, err := Decode(FromClient, []byte(solo))
	soloCall, isCall := decoded.(Call)
	if err != nil || !isCall || !soloCall.Solo {
		t.Fatalf("solo without a device: %v %#v", err, decoded)
	}
}

func TestEncodeRefusesWhatDecodeRefuses(t *testing.T) {
	c := sampleCall()
	c.Env = map[string]string{"bad key": "x"}
	if _, err := Encode(c); !errors.Is(err, ErrProtocol) {
		t.Fatal(err)
	}
	if _, err := Encode(Stdin{B64: make([]byte, MaxChunk+1)}); !errors.Is(err, ErrProtocol) {
		t.Fatal(err)
	}
	big := sampleCall()
	big.Args = json.RawMessage(`{"s":"` + strings.Repeat("a", MaxRequest) + `"}`)
	if _, err := Encode(big); !errors.Is(err, ErrProtocol) {
		t.Fatal(err)
	}
}

// failingReader serves a header and fails the test if anything after it is read.
type failingReader struct {
	t   *testing.T
	hdr []byte
}

func (r *failingReader) Read(p []byte) (int, error) {
	if len(r.hdr) == 0 {
		r.t.Fatal("body read after an oversized header")
	}
	n := copy(p, r.hdr)
	r.hdr = r.hdr[n:]
	return n, nil
}

func TestOversizedFramesRefusedBeforeBody(t *testing.T) {
	for _, c := range []struct {
		dir   Direction
		n     uint32
		first bool
	}{{n: MaxRequest + 1, dir: FromClient, first: true}, {n: MaxFrame + 1, dir: FromClient},
		{n: MaxFrame + 1, dir: FromServer}, {n: 0, dir: FromServer}, {n: ^uint32(0), dir: FromClient, first: true}} {
		hdr := binary.BigEndian.AppendUint32(nil, c.n)
		if _, err := ReadFrame(&failingReader{t: t, hdr: hdr}, c.dir, c.first); !errors.Is(err, ErrProtocol) {
			t.Fatalf("%d: %v", c.n, err)
		}
	}
}

func TestFrameOrder(t *testing.T) {
	stdin, _ := AppendFrame(nil, Stdin{B64: []byte("x")})
	if _, err := ReadFrame(bytes.NewReader(stdin), FromClient, true); !errors.Is(err, ErrProtocol) {
		t.Fatal("stdin accepted as the first frame")
	}
	call, err := AppendFrame([]byte{}, sampleCall())
	check(t, err)
	if _, err := ReadFrame(bytes.NewReader(call), FromClient, false); !errors.Is(err, ErrProtocol) {
		t.Fatal("a second call accepted")
	}
	if _, err := ReadFrame(bytes.NewReader(nil), FromClient, true); !errors.Is(err, io.EOF) {
		t.Fatalf("clean EOF: %v", err)
	}
	if len(call) < 7 {
		t.Fatal("short frame")
	}
	if _, err := ReadFrame(bytes.NewReader(call[:7]), FromClient, true); !errors.Is(err, ErrProtocol) {
		t.Fatalf("partial: %v", err)
	}
}

func TestDepthCap(t *testing.T) {
	deep := strings.Repeat(`{"a":`, MaxDepth) + "1" + strings.Repeat("}", MaxDepth)
	if Validate([]byte(deep)) != nil {
		t.Fatal("depth at the cap refused")
	}
	deeper := strings.Repeat("[", MaxDepth+1) + strings.Repeat("]", MaxDepth+1)
	if !errors.Is(Validate([]byte(deeper)), ErrProtocol) {
		t.Fatal("depth over the cap accepted")
	}
}

func pair(t *testing.T) (*Conn, *Conn) {
	t.Helper()
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	conv := func(fd int) *net.UnixConn {
		f := os.NewFile(uintptr(fd), "sp")
		c, ferr := net.FileConn(f)
		check(t, ferr)
		check(t, f.Close())
		u, ok := c.(*net.UnixConn)
		if !ok {
			t.Fatal("not a unix connection")
		}
		return u
	}
	server, serr := NewServerConn(conv(fds[1]), time.Now().Add(5*time.Second))
	if serr != nil || server == nil {
		t.Fatal(serr)
	}
	client := NewClientConn(conv(fds[0]))
	t.Cleanup(func() { _ = client.Close(); _ = server.Close() })
	deadline := time.Now().Add(5 * time.Second)
	check(t, client.SetReadDeadline(deadline))
	check(t, server.SetReadDeadline(deadline))
	return client, server
}

func openFDs(t *testing.T) int {
	ents, err := os.ReadDir("/proc/self/fd")
	if err != nil {
		t.Fatal(err)
	}
	return len(ents)
}

func TestConnPassesDeclaredDescriptors(t *testing.T) {
	client, server := pair(t)
	dir := t.TempDir()
	path := filepath.Join(dir, "in.txt")
	check(t, os.WriteFile(path, []byte("input"), 0o600))
	in, err := os.Open(path) //nolint:gosec // a test fixture
	check(t, err)
	t.Cleanup(func() { _ = in.Close() })
	r, w, _ := os.Pipe()
	t.Cleanup(func() { _ = r.Close() })
	t.Cleanup(func() { _ = w.Close() })
	call := sampleCall()
	call.FDs = []FDSpec{{"input", FDInFile}, {"tree", FDInDir}}
	check(t, client.Send(call, in, r))
	f, files, err := server.Recv()
	if err != nil {
		t.Fatal(err)
	}
	if f.Type() != TCall || len(files) != 2 {
		t.Fatalf("%v %d", f, len(files))
	}
	t.Cleanup(func() { _ = files[0].Close() })
	t.Cleanup(func() { _ = files[1].Close() })
	check(t, CheckFD(FDInFile, files[0]))
	check(t, CheckFD(FDInDir, files[0])) // an in-dir is a regular tar file
	for _, k := range []FDKind{FDInFile, FDInDir, FDEnvFile} {
		if CheckFD(k, files[1]) == nil {
			t.Fatalf("a pipe passed as %s", k) // a writer that never closes would hold the copy forever
		}
	}
	buf := make([]byte, 5)
	if n, _ := files[0].Read(buf); string(buf[:n]) != "input" {
		t.Fatalf("read %q", buf[:n])
	}
	fl, _ := fcntlGetfl(files[0])
	if r, _, _ := syscall.Syscall(syscall.SYS_FCNTL, files[0].Fd(), syscall.F_GETFD, 0); r&syscall.FD_CLOEXEC == 0 {
		t.Fatalf("received descriptor is inheritable (flags %x)", fl)
	}
	// Server → client: an artifact with its descriptor, then exit.
	check(t, server.Send(Artifact{Name: "out.bin", Kind: ArtifactFile, Size: 5, Mode: 0o600}, in))
	check(t, server.Send(Exit{Code: 0}))
	af, afiles, err := client.Recv()
	if err != nil || af.Type() != TArtifact || len(afiles) != 1 {
		t.Fatalf("%v %v %d", af, err, len(afiles))
	}
	check(t, afiles[0].Close())
	if ef, efiles, rerr := client.Recv(); rerr != nil || ef.Type() != TExit || len(efiles) != 0 {
		t.Fatalf("%v %v", ef, rerr)
	}
	check(t, server.Close())
	if _, _, rerr := client.Recv(); !IsEOF(rerr) {
		t.Fatalf("want EOF, got %v", rerr)
	}
}

func TestCheckFDRefusesWritablePathAndDirectory(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "f")
	check(t, os.WriteFile(path, nil, 0o600))
	rw, err := os.OpenFile(path, os.O_RDWR, 0) //nolint:gosec // a test fixture
	check(t, err)
	t.Cleanup(func() { _ = rw.Close() })
	if CheckFD(FDInFile, rw) == nil {
		t.Fatal("writable descriptor accepted")
	}
	pfd, err := syscall.Open(path, oPath|syscall.O_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	pf := os.NewFile(uintptr(pfd), "opath")
	t.Cleanup(func() { _ = pf.Close() })
	if CheckFD(FDInFile, pf) == nil {
		t.Fatal("O_PATH descriptor accepted")
	}
	d, err := os.Open(dir) //nolint:gosec // a test fixture
	check(t, err)
	t.Cleanup(func() { _ = d.Close() })
	for _, k := range []FDKind{FDInFile, FDInDir, FDEnvFile} {
		if CheckFD(k, d) == nil {
			t.Fatalf("directory accepted as %s", k)
		}
	}
}

// rawSend writes bytes with descriptors, bypassing Send's own checks, as a hostile peer would.
func rawSend(t *testing.T, c *Conn, b []byte, files ...*os.File) {
	var oob []byte
	if len(files) > 0 {
		fds := []int{}
		for _, f := range files {
			fds = append(fds, int(f.Fd()))
		}
		oob = syscall.UnixRights(fds...)
	}
	if _, _, err := c.Unix().WriteMsgUnix(b, oob, nil); err != nil {
		t.Fatal(err)
	}
}

func TestConnRefusesUndeclaredDescriptorsAndClosesThem(t *testing.T) {
	cases := []struct {
		frame Frame
		name  string
		n     int
		first bool
	}{
		{name: "fd on stdin", frame: Stdin{B64: []byte("x")}, n: 1},
		{name: "extra fd on call", frame: sampleCall(), first: true, n: 1},
		{name: "too many fds", frame: sampleCall(), first: true, n: MaxFDs + 1},
	}
	for _, c := range cases {
		client, server := pair(t)
		if !c.first {
			if err := client.Send(sampleCall()); err != nil {
				t.Fatal(err)
			}
			if _, _, err := server.Recv(); err != nil {
				t.Fatal(err)
			}
		}
		files := []*os.File{}
		for i := 0; i < c.n; i++ {
			r, w, _ := os.Pipe()
			t.Cleanup(func() { _ = r.Close() })
			t.Cleanup(func() { _ = w.Close() })
			files = append(files, r)
		}
		before := openFDs(t)
		buf, _ := AppendFrame(nil, c.frame)
		rawSend(t, client, buf, files...)
		if _, got, err := server.Recv(); !errors.Is(err, ErrProtocol) || got != nil {
			t.Fatalf("%s: want refusal, got %v", c.name, err)
		}
		if after := openFDs(t); after > before {
			t.Fatalf("%s: %d descriptors leaked", c.name, after-before)
		}
	}
}

func TestConnRefusesOversizeCallBeforeReadingBody(t *testing.T) {
	client, server := pair(t)
	rawSend(t, client, binary.BigEndian.AppendUint32(nil, MaxRequest+1))
	if _, _, err := server.Recv(); !errors.Is(err, ErrProtocol) {
		t.Fatalf("got %v", err)
	}
}

func TestConnReadDeadline(t *testing.T) {
	client, server := pair(t)
	check(t, server.SetReadDeadline(time.Now().Add(20*time.Millisecond)))
	rawSend(t, client, []byte{0, 0})
	if _, _, err := server.Recv(); !errors.Is(err, os.ErrDeadlineExceeded) {
		t.Fatalf("got %v", err)
	}
}

func TestQuarantineCopiesOnceWithinItsLimit(t *testing.T) {
	path := filepath.Join(t.TempDir(), "in")
	check(t, os.WriteFile(path, []byte("0123456789"), 0o600))
	f, err := os.Open(path) //nolint:gosec // a test fixture
	check(t, err)
	t.Cleanup(func() { _ = f.Close() })
	var dst bytes.Buffer
	if n, qerr := Quarantine(&dst, f, 10); qerr != nil || n != 10 || dst.String() != "0123456789" {
		t.Fatal(n, qerr, dst.String())
	}
	if _, qerr := Quarantine(&bytes.Buffer{}, f, 9); !errors.Is(qerr, ErrProtocol) {
		t.Fatal("an input over its limit was copied")
	}
	r, w, err := os.Pipe()
	check(t, err)
	t.Cleanup(func() { _ = r.Close(); _ = w.Close() })
	if _, err := Quarantine(&bytes.Buffer{}, r, 10); !errors.Is(err, ErrProtocol) {
		t.Fatal("a pipe was copied")
	}
	// A file that grows while it is copied is refused.
	if _, err := Quarantine(growing{path: path}, f, 100); !errors.Is(err, ErrProtocol) {
		t.Fatal("an input that changed during the copy was accepted")
	}
}

// growing appends to the source file whenever the copy writes.
type growing struct {
	path string
}

func (g growing) Write(p []byte) (int, error) {
	w, err := os.OpenFile(g.path, os.O_APPEND|os.O_WRONLY, 0) //nolint:gosec // a test fixture
	if err == nil {
		_, _ = w.WriteString("more")
		_ = w.Close()
	}
	return len(p), nil
}

func TestLateDescriptorIsRefusedAndClosed(t *testing.T) {
	client, server := pair(t)
	c := sampleCall()
	c.FDs = []FDSpec{{Name: "input", Kind: FDInFile}}
	buf, err := AppendFrame([]byte{}, c)
	check(t, err)
	if len(buf) < 2 {
		t.Fatal("short frame")
	}
	r, w, err := os.Pipe()
	check(t, err)
	t.Cleanup(func() { _ = r.Close(); _ = w.Close() })
	before := openFDs(t)
	rawSend(t, client, buf[:1])    // the first byte, without its descriptor
	rawSend(t, client, buf[1:], r) // the descriptor arrives with a later byte
	if _, got, err := server.Recv(); !errors.Is(err, ErrProtocol) || got != nil {
		t.Fatalf("want a refusal, got %v", err)
	}
	if openFDs(t) > before {
		t.Fatal("the late descriptor leaked")
	}
}

func TestServerConnNeedsAnAdmissionDeadline(t *testing.T) {
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	check(t, err)
	f := os.NewFile(uintptr(fds[0]), "sp")
	c, err := net.FileConn(f)
	check(t, err)
	check(t, f.Close())
	t.Cleanup(func() { _ = c.Close(); _ = syscall.Close(fds[1]) })
	u, ok := c.(*net.UnixConn)
	if !ok {
		t.Fatal("not unix")
	}
	if _, err := NewServerConn(u, time.Time{}); !errors.Is(err, ErrProtocol) {
		t.Fatal("a server connection without a deadline was made")
	}
}

func TestPartialFrameEndsAtTheDeadlineWithItsIdentityAndClosesDescriptors(t *testing.T) {
	client, server := pair(t)
	c := sampleCall()
	c.FDs = []FDSpec{{Name: "input", Kind: FDInFile}}
	buf, err := AppendFrame([]byte{}, c)
	check(t, err)
	if len(buf) < 10 {
		t.Fatal("short frame")
	}
	r, w, err := os.Pipe()
	check(t, err)
	t.Cleanup(func() { _ = r.Close(); _ = w.Close() })
	before := openFDs(t)
	rawSend(t, client, buf[:10], r) // header and part of the body, then nothing
	type received struct {
		err   error
		files []*os.File
	}
	done := make(chan received, 1)
	go func() { _, files, err := server.Recv(); done <- received{err, files} }()
	// The deadline passes only once Recv has taken the 10 bytes: one that passed first would end the read at a frame boundary.
	for unread(t, server) != 0 {
		time.Sleep(time.Millisecond) // pair's admission deadline (5 s) bounds the wait
	}
	check(t, server.SetReadDeadline(time.Now()))
	got := <-done
	if !errors.Is(got.err, os.ErrDeadlineExceeded) || !errors.Is(got.err, ErrProtocol) || got.files != nil {
		t.Fatalf("got %v", got.err)
	}
	if openFDs(t) > before {
		t.Fatal("a descriptor of the partial frame leaked")
	}
}

// unread is how many bytes wait in the connection's receive queue.
func unread(t *testing.T, c *Conn) int {
	t.Helper()
	raw, err := c.Unix().SyscallConn()
	if err != nil {
		t.Fatal(err)
	}
	n, ierr := 0, error(nil)
	check(t, raw.Control(func(fd uintptr) { n, ierr = unix.IoctlGetInt(int(fd), unix.SIOCINQ) }))
	check(t, ierr)
	return n
}

type timeoutReader struct{ b []byte }

func (r *timeoutReader) Read(p []byte) (int, error) {
	if len(r.b) == 0 {
		return 0, os.ErrDeadlineExceeded
	}
	n := copy(p, r.b)
	r.b = r.b[n:]
	return n, nil
}

func TestReadFrameKeepsTimeoutIdentity(t *testing.T) {
	buf, err := AppendFrame([]byte{}, sampleCall())
	check(t, err)
	if len(buf) < 10 {
		t.Fatal("short frame")
	}
	for _, cut := range []int{2, 10} {
		_, err := ReadFrame(&timeoutReader{b: buf[:cut]}, FromClient, true)
		if !errors.Is(err, os.ErrDeadlineExceeded) || !errors.Is(err, ErrProtocol) {
			t.Fatalf("cut %d: %v", cut, err)
		}
	}
}

func TestRawMembersAreTypedBeforeDecoding(t *testing.T) {
	call := string(payloadOf(t, sampleCall()))
	cases := map[string]struct {
		payload string
		dir     Direction
	}{
		"null env value":         {strings.Replace(call, `"json"}`, `null}`, 1), FromClient},
		"explicit empty device":  {strings.Replace(call, `"device":"a-1"`, `"device":""`, 1), FromClient},
		"explicit zero deadline": {strings.Replace(call, `"deadline_ms":5000`, `"deadline_ms":0`, 1), FromClient},
		"run_owner_only false":   {strings.Replace(call, `"cwd"`, `"run_owner_only":false,"cwd"`, 1), FromClient},
		"solo false":             {strings.Replace(call, `"cwd"`, `"solo":false,"cwd"`, 1), FromClient},
		"pinned false":           {strings.Replace(call, `"cwd"`, `"pinned":false,"cwd"`, 1), FromClient},
		"explicit empty session": {strings.Replace(call, `"cwd"`, `"session":"","cwd"`, 1), FromClient},
		"session not an id":      {strings.Replace(call, `"cwd"`, `"session":"a/b","cwd"`, 1), FromClient},
		"session too long":       {strings.Replace(call, `"cwd"`, `"session":"abcdefghijklmno","cwd"`, 1), FromClient},
		"numeric b64":            {`{"t":"out","b64":[104,105]}`, FromServer},
		"unpadded b64":           {`{"t":"out","b64":"YQ"}`, FromServer},
		"escaped b64":            {`{"t":"out","b64":"\u0059Q=="}`, FromServer},
		"string cols":            {strings.Replace(call, `"cols":120`, `"cols":"120"`, 1), FromClient},
		"float code":             {`{"t":"exit","code":1.0,"timing":{"dispatch_ns":0,"device_ns":0}}`, FromServer},
		"null result":            {`{"t":"exit","code":0,"result":null,"timing":{"dispatch_ns":0,"device_ns":0}}`, FromServer},
		"empty phase":            {`{"t":"exit","code":1,"error":{"code":"busy","message":"","phase":""},"timing":{"dispatch_ns":0,"device_ns":0}}`, FromServer},
	}
	for name, c := range cases {
		if _, err := Decode(c.dir, []byte(c.payload)); !errors.Is(err, ErrProtocol) {
			t.Errorf("%s: accepted\n%s", name, c.payload)
		}
	}
	owner := sampleCall()
	owner.RunOwnerOnly = true
	got, err := Decode(FromClient, payloadOf(t, owner))
	if c, ok := got.(Call); err != nil || !ok || !c.RunOwnerOnly {
		t.Fatalf("run_owner_only did not round-trip: %v", err)
	}
	owner.Session = "sess-1"
	got, err = Decode(FromClient, payloadOf(t, owner))
	if c, ok := got.(Call); err != nil || !ok || c.Session != "sess-1" {
		t.Fatalf("session did not round-trip: %v", err)
	}
	owner.Pinned = true
	got, err = Decode(FromClient, payloadOf(t, owner))
	if c, ok := got.(Call); err != nil || !ok || !c.Pinned {
		t.Fatalf("pinned did not round-trip: %v", err)
	}
}

func TestEncodeRefusesWhatTheReceiverWould(t *testing.T) {
	if b, err := Encode(Stdin{}); err != nil || string(b) != `{"t":"stdin","b64":""}` {
		t.Fatalf("zero stdin: %s %v", b, err)
	}
	for name, f := range map[string]Frame{
		"duplicate raw key": Event{Kind: "x", Data: json.RawMessage(`{"a":1,"a":2}`)},
		"deep raw member":   Exit{Result: json.RawMessage(strings.Repeat("[", MaxDepth+1) + strings.Repeat("]", MaxDepth+1))},
		"lone surrogate":    Exit{Result: json.RawMessage(`"\ud800"`)},
	} {
		if _, err := Encode(f); !errors.Is(err, ErrProtocol) {
			t.Errorf("%s: encoded", name)
		}
	}
}

func TestLiteralUnicodeInARawMemberRoundTrips(t *testing.T) {
	ev := Event{Kind: "x", Data: json.RawMessage(`{"label":"café 😀"}`)}
	b, err := Encode(ev)
	check(t, err)
	got, err := Decode(FromServer, b)
	check(t, err)
	if !reflect.DeepEqual(canon(got), canon(ev)) {
		t.Fatalf("%s", b)
	}
}

func check(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func TestCallOrigin(t *testing.T) {
	c := sampleCall()
	c.Origin = OriginCodeMode
	payload := payloadOf(t, c)
	frame, err := Decode(FromClient, payload)
	check(t, err)
	got, ok := frame.(Call)
	if !ok || got.Origin != OriginCodeMode || !got.Origin.Restricted() {
		t.Fatalf("origin lost in transit: %#v", frame)
	}
	bad := strings.Replace(string(payload), "code_mode", "root", 1)
	if _, decodeErr := Decode(FromClient, []byte(bad)); !errors.Is(decodeErr, ErrProtocol) {
		t.Fatalf("unknown origin: %v", decodeErr)
	}

}

func TestCallFlowEnvIsTypedScopedAndBounded(t *testing.T) {
	c := sampleCall()
	c.Verb = "test"
	c.FlowEnv = map[string]string{"lower_CASE": "  données \"avec guillemets\"  ", "EMPTY": ""}
	payload := payloadOf(t, c)
	frame, err := Decode(FromClient, payload)
	check(t, err)
	got, ok := frame.(Call)
	if !ok || got.FlowEnv["lower_CASE"] != c.FlowEnv["lower_CASE"] || len(got.FlowEnv) != 2 || len(got.Env) != len(c.Env) {
		t.Fatal("flow_env failed to round-trip separately from env")
	}

	c.Verb = "look"
	if _, err := Encode(c); !errors.Is(err, ErrProtocol) {
		t.Fatalf("flow_env accepted on a different verb: %v", err)
	}
	c.Verb = "test"
	for _, values := range []map[string]string{
		{"K=V": "other"},
		{"NAME": "value\x00suffix"},
		{"NAME": "value\nsuffix"},
		{"NAME": "value\u2028suffix"},
		{"NAME": strings.Repeat("\\", MaxFlowEnvJSON/2)},
		{"NAME": strings.Repeat("測", MaxFlowEnvJSON/5)},
	} {
		c.FlowEnv = values
		if _, err := Encode(c); !errors.Is(err, ErrProtocol) {
			t.Errorf("invalid flow_env accepted: %v", err)
		}
	}
	payload = []byte(strings.Replace(string(payload), `"EMPTY":""`, `"EMPTY":null`, 1))
	if _, err := Decode(FromClient, payload); !errors.Is(err, ErrProtocol) {
		t.Fatalf("null flow_env value accepted: %v", err)
	}
}

func TestFlowEnvRejectsEveryLegacyLineSeparatorWithoutLeakingValues(t *testing.T) {
	const secret = "must-not-appear-in-wire-errors"
	call := sampleCall()
	call.Verb = "test"
	for _, separator := range "\x00\n\r\v\f\x1c\x1d\x1e\u0085\u2028\u2029" {
		call.FlowEnv = map[string]string{"KEY": secret + string(separator) + "BAD=1"}
		_, err := Encode(call)
		if !errors.Is(err, ErrProtocol) || strings.Contains(err.Error(), secret) {
			t.Errorf("invalid separator U+%04X was accepted or its secret disclosed", separator)
		}
	}
	for _, key := range []string{"", "1BAD", "A B", "K=V", strings.Repeat("A", 129)} {
		call.FlowEnv = map[string]string{key: secret}
		_, err := Encode(call)
		if !errors.Is(err, ErrProtocol) || strings.Contains(err.Error(), secret) {
			t.Fatalf("invalid key was accepted or its secret disclosed")
		}
	}
	call.FlowEnv = make(map[string]string, 129)
	for i := range 128 {
		call.FlowEnv[fmt.Sprintf("K%d", i)] = secret
	}
	if _, err := Encode(call); err != nil {
		t.Fatal("valid map at key count limit refused")
	}
	call.FlowEnv["OVER_LIMIT"] = secret
	if _, err := Encode(call); !errors.Is(err, ErrProtocol) || strings.Contains(err.Error(), secret) {
		t.Fatal("entry cap was ignored or the error leaked its value")
	}
}

func TestFlowEnvWirePresenceRequiresANonemptyStringObject(t *testing.T) {
	for _, verb := range []VerbName{"test", "look"} {
		call := sampleCall()
		call.Verb = verb
		raw := string(payloadOf(t, call))
		for _, invalid := range []string{`{}`, `null`, `43`, `[]`, `{"K":43}`, `{"K":null}`} {
			payload := []byte(strings.TrimSuffix(raw, "}") + `,"flow_env":` + invalid + "}")
			if _, err := Decode(FromClient, payload); !errors.Is(err, ErrProtocol) {
				t.Errorf("%s accepted invalid flow_env %s: %v", verb, invalid, err)
			}
		}
	}
}

func TestEmptyFlowEnvEncodesLikeAnOmittedField(t *testing.T) {
	call := sampleCall()
	want := payloadOf(t, call)
	call.FlowEnv = map[string]string{}
	got := payloadOf(t, call)
	if !bytes.Equal(got, want) {
		t.Fatalf("empty flow map changed a non-flow call: %s", got)
	}
}

func TestLaunchSecretsAreScopedAndBounded(t *testing.T) {
	call := sampleCall()
	call.Verb = "up"
	call.LaunchSecrets = map[string]string{"fixture.password": "line one\nline two"}
	valid := payloadOf(t, call)
	frame, err := Decode(FromClient, valid)
	check(t, err)
	decoded, ok := frame.(Call)
	if !ok {
		t.Fatalf("expected Call, got %T", frame)
	}
	if got := decoded.LaunchSecrets["fixture.password"]; got != "line one\nline two" {
		t.Fatal("launch secret was not preserved")
	}
	call.Verb = "look"
	if _, err := Encode(call); !errors.Is(err, ErrProtocol) {
		t.Fatal("launch secrets scope was not enforced")
	}

	call.Verb = "up"
	call.LaunchSecrets = nil
	raw := string(payloadOf(t, call))
	for _, invalid := range []string{"{}", "null", "[1]", "{\"key\":1}"} {
		if _, err := Decode(FromClient, []byte(strings.TrimSuffix(raw, "}")+",\"launch_secrets\":"+invalid+"}")); !errors.Is(err, ErrProtocol) {
			t.Fatal("accepted an explicit invalid launch secret map")
		}
	}
	many := make(map[string]string)
	for i := range 129 {
		many[fmt.Sprintf("name%d", i)] = "value"
	}
	big := make(map[string]string)
	for i := range 9 {
		big[fmt.Sprintf("name%d", i)] = strings.Repeat("x", MaxEnvValue)
	}
	for _, invalid := range []map[string]string{
		{}, many, big,
		{strings.Repeat("x", 129): "value"}, {"": "value"},
		{"key": strings.Repeat("x", MaxEnvValue+1)}, {"key": "sensitive\x00data"}, {"bad\x00key": "value"},
	} {
		if err := ValidateLaunchSecrets(invalid); !errors.Is(err, ErrProtocol) {
			t.Fatal("launch secret guard accepted invalid input")
		}
	}
}

// A device's key crosses the wire whole, a call without one is as it was, and what is no key is refused without being repeated.
func TestDeviceKeyCrossesTheWire(t *testing.T) {
	const key = "made-up-key-of-a-private-device-in-a-test"
	call := sampleCall()
	plain := string(payloadOf(t, call))
	if strings.Contains(plain, "device_key") {
		t.Fatalf("a call without a key names one: %s", plain)
	}
	call.DeviceKey = key
	frame, err := Decode(FromClient, payloadOf(t, call))
	check(t, err)
	if decoded, ok := frame.(Call); !ok || decoded.DeviceKey != key {
		t.Fatalf("the key was not preserved (%T)", frame)
	}
	for _, invalid := range []string{`""`, `null`, `1`, `["` + key + `"]`, `"short-secret"`, `"` + key + ` secret"`, `"` + key + `\n"`,
		`"` + strings.Repeat("secret", 60) + `"`} {
		_, err := Decode(FromClient, []byte(strings.TrimSuffix(plain, "}")+`,"device_key":`+invalid+"}"))
		if !errors.Is(err, ErrProtocol) || strings.Contains(err.Error(), "secret") {
			t.Errorf("device_key %.30s: %v", invalid, err)
		}
	}
}

// A parked artifact names its blob and attaches nothing; every other artifact attaches exactly one descriptor.
func TestParkedArtifactAttachesNoDescriptor(t *testing.T) {
	out := strings.Repeat("ab", 32)
	parked := Artifact{Name: "rec", Kind: ArtifactFile, Out: out, Size: MaxInlineArtifact + 1, Mode: 0o644}
	if err := attached(parked, 0); err != nil {
		t.Fatalf("a parked artifact with no descriptor: %v", err)
	}
	if err := attached(parked, 1); !errors.Is(err, ErrProtocol) {
		t.Fatalf("a parked artifact with a descriptor: %v", err)
	}
	plain := Artifact{Name: "rec", Kind: ArtifactFile, Size: 5, Mode: 0o644}
	if err := attached(plain, 0); !errors.Is(err, ErrProtocol) {
		t.Fatalf("an inline artifact without a descriptor: %v", err)
	}
	payload, err := Encode(parked)
	if err != nil {
		t.Fatal(err)
	}
	got, err := Decode(FromServer, payload)
	if a, ok := got.(Artifact); err != nil || !ok || a != parked {
		t.Fatalf("round trip: %v %v", got, err)
	}
}

// The Exit frame of a tap carries its stages (Timing.StagesNS); the codec must take what the server sends.
func TestExitCarriesStages(t *testing.T) {
	raw, err := Encode(Exit{Timing: Timing{DispatchNS: 1, DeviceNS: 2, StagesNS: map[string]int64{"ready": 3}}})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := Decode(FromServer, raw); err != nil {
		t.Fatal(err)
	}
}
