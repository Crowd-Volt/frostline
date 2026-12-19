package appium

import (
	"archive/zip"
	"bytes"
	"context"
	"errors"
	"hash/crc32"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const tcpHeader = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"

func tcpRow(local, state, uid, inode string) string {
	return "   0: " + local + " 00000000:0000 " + state + " 00000000:00000000 00:00000000 00000000  " + uid + "        0 " + inode + " 1 0000000000000000 100 0 0 10 0\n"
}

func procNet(t *testing.T, tcp, tcp6 string) string {
	t.Helper()
	dir := t.TempDir()
	write(t, filepath.Join(dir, "tcp"), []byte(tcpHeader+tcp))
	if tcp6 != "" {
		write(t, filepath.Join(dir, "tcp6"), []byte(tcpHeader+tcp6))
	}
	return dir
}

// Only listening rows on the port count, from both tables: an IPv6 wildcard also takes 127.0.0.1's connections.
func TestListenersReadsBothTables(t *testing.T) {
	dir := procNet(t,
		tcpRow("0100007F:1FA4", "0A", "1000", "38236")+ // 127.0.0.1:8100 listening: counts
			tcpRow("0100007F:1FA4", "01", "1001", "1")+ // an established connection on the port: not a listener
			tcpRow("0100007F:238C", "0A", "1001", "2"), // 9100: another port
		tcpRow("00000000000000000000000000000000:1FA4", "0A", "1002", "77")) // [::]:8100
	got, err := Listeners(dir, 8100)
	if err != nil || len(got) != 2 || got[0] != (Listener{Address: "0100007F", UID: 1000, Inode: 38236}) || got[1].UID != 1002 || got[1].Inode != 77 {
		t.Fatalf("Listeners = %+v, %v", got, err)
	}
	if got, err := Listeners(procNet(t, tcpRow("0100007F:1FA4", "0A", "1000", "5"), ""), 8100); err != nil || len(got) != 1 {
		t.Fatalf("no tcp6 table: %+v, %v", got, err)
	}
	if _, err := Listeners(procNet(t, "   0: short row\n", ""), 8100); err == nil {
		t.Fatal("a short row was read")
	}
}

// MEASURED 12-19 on a lab: a run's own listeners are the caller's uid (the device runs in the caller's user unit).
func TestOwnedByRefusesAnotherAccountsListener(t *testing.T) {
	own := procNet(t, tcpRow("0100007F:1FA4", "0A", "1000", "38236"), "")
	if err := OwnedBy(own, 1000)(8100); err != nil {
		t.Fatalf("own listener: %v", err)
	}
	if err := OwnedBy(own, 1000)(9100); err != nil {
		t.Fatalf("no listener yet: %v", err)
	}
	squat := procNet(t, tcpRow("0100007F:1FA4", "0A", "1000", "1"), tcpRow("00000000000000000000000000000000:1FA4", "0A", "1001", "99"))
	err := OwnedBy(squat, 1000)(8100)
	if err == nil || !strings.Contains(err.Error(), "uid 1001") || !strings.Contains(err.Error(), "inode 99") {
		t.Fatalf("squat: %v", err)
	}
}

// F3: WebDriverAgent's port answered, but another account holds it: no ready line, the run stops, its device goes.
func TestRunRefusesAPortAnotherAccountHolds(t *testing.T) {
	app, products := fixtures(t)
	for _, port := range []int{8100, 9100} {
		e, out := env(func(ctx context.Context) (int, []byte) {
			<-ctx.Done()
			return 130, nil
		}, func() (Status, error) { return Status{Version: "26.5", Ready: true}, nil })
		e.TempDir = t.TempDir()
		e.Owned = func(p int) error {
			if p == port {
				return errors.New("port held by another account (uid 1001, socket inode 99)")
			}
			return nil
		}
		code, failure := Run(context.Background(), &Options{WDA: products, App: app, Port: 8100, Minutes: 1}, "appium", e)
		if code != 2 || failure == nil || failure.Kind != "permission" || !strings.Contains(failure.Message, "uid 1001") || out.Len() != 0 {
			t.Fatalf("port %d: Run = %d %+v, ready line %q", port, code, failure, out.String())
		}
		if entries, _ := os.ReadDir(e.TempDir); len(entries) != 0 {
			t.Fatalf("stage left behind: %v", entries)
		}
	}
}

// F5: a device of that name is up (the person's own): refused before anything starts, and nothing takes it down.
func TestRunRefusesADeviceThatIsUp(t *testing.T) {
	for _, tc := range []struct {
		list   string
		reason string
		code   int
	}{
		{`{"ok":true,"devices":[{"device":"appium","state":"ready"}]}`, "is up (ready)", 2},
		{`{"ok":true,"devices":[{"device":"appium","state":"starting"}]}`, "is up (starting)", 2},
		{`not json`, "cannot list", 1},
	} {
		var calls []string
		e, _ := env(nil, nil)
		e.Call = func(_ context.Context, device string, args []string, _ io.Writer) (int, []byte) {
			calls = append(calls, device+" "+strings.Join(args, " "))
			return 0, []byte(tc.list)
		}
		e.TempDir = t.TempDir()
		code, failure := Run(context.Background(), &Options{WDA: "w", App: "a.app", Port: 8100, Minutes: 1}, "appium", e)
		if code != tc.code || failure == nil || !strings.Contains(failure.Message, tc.reason) {
			t.Fatalf("%s: Run = %d %+v", tc.list, code, failure)
		}
		if len(calls) != 1 || calls[0] != "appium device list" {
			t.Fatalf("%s: calls = %q (only the list, never test or down)", tc.list, calls)
		}
	}
}

// F7: Ctrl-C while staging stops the copy.
func TestRunStopsWhileStaging(t *testing.T) {
	app, products := fixtures(t)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	e, _ := env(nil, nil)
	e.TempDir = t.TempDir()
	code, failure := Run(ctx, &Options{WDA: products, App: app, Port: 8100, Minutes: 1}, "appium", e)
	if code != 130 || failure == nil || failure.Kind != "interrupted" {
		t.Fatalf("Run = %d %+v", code, failure)
	}
	if _, err := Stage(ctx, &Options{WDA: products, App: app, Port: 8100}, t.TempDir()); !errors.Is(err, context.Canceled) {
		t.Fatalf("Stage = %v", err)
	}
}

type zipEntry struct {
	name string
	body string
	mode os.FileMode
}

func zipWith(t *testing.T, extra ...zipEntry) string {
	t.Helper()
	info := string(infoPlist(t, "com.facebook.WebDriverAgentRunner.xctrunner"))
	entries := append([]zipEntry{
		{name: "WebDriverAgentRunner-Runner.app/Info.plist", body: info},
		{name: "WebDriverAgentRunner-Runner.app/PlugIns/WebDriverAgentRunner.xctest/WebDriverAgentRunner", body: "x"},
	}, extra...)
	var buf bytes.Buffer
	w := zip.NewWriter(&buf)
	for _, e := range entries {
		h := &zip.FileHeader{Name: e.name, Method: zip.Store}
		h.SetMode(e.mode | 0o644)
		f, err := w.CreateHeader(h)
		must(t, err)
		_, err = io.WriteString(f, e.body)
		must(t, err)
	}
	must(t, w.Close())
	path := filepath.Join(t.TempDir(), "wda.zip")
	write(t, path, buf.Bytes())
	return path
}

// F2: each bad entry sits in an otherwise good runner zip, so only the check that names it can refuse it.
func TestStageRefusesBadZipEntriesOfAGoodRunner(t *testing.T) {
	app, _ := fixtures(t)
	if _, err := Stage(t.Context(), &Options{WDA: zipWith(t), App: app, Port: 8100}, t.TempDir()); err != nil {
		t.Fatalf("the good runner: %v", err)
	}
	for _, tc := range []struct {
		want  string
		entry zipEntry
	}{
		{"unsafe name", zipEntry{name: "WebDriverAgentRunner-Runner.app/../../escape", body: "x"}},
		{"unsafe name", zipEntry{name: "WebDriverAgentRunner-Runner.app/a/../../../escape", body: "x"}},
		{"unsafe name", zipEntry{name: `WebDriverAgentRunner-Runner.app/..\..\escape`, body: "x"}},
		{"not a folder or regular file", zipEntry{name: "WebDriverAgentRunner-Runner.app/link", mode: os.ModeSymlink, body: "/etc/passwd"}},
		{"not a folder or regular file", zipEntry{name: "WebDriverAgentRunner-Runner.app/fifo", mode: os.ModeNamedPipe}},
	} {
		parent := t.TempDir()
		stage := filepath.Join(parent, "stage")
		must(t, os.Mkdir(stage, 0o700))
		_, err := Stage(t.Context(), &Options{WDA: zipWith(t, tc.entry), App: app, Port: 8100}, stage)
		if err == nil || !strings.Contains(err.Error(), tc.want) {
			t.Errorf("%s: %v, want %q", tc.entry.name, err, tc.want)
		}
		if entries, _ := os.ReadDir(parent); len(entries) != 1 {
			t.Errorf("%s: wrote beside the stage: %v", tc.entry.name, entries)
		}
	}
}

// F8: an entry with more data than it declares is an error, not a quiet cut.
func TestStageRefusesAnEntryLongerThanDeclared(t *testing.T) {
	app, _ := fixtures(t)
	info := string(infoPlist(t, "com.facebook.WebDriverAgentRunner.xctrunner"))
	var buf bytes.Buffer
	w := zip.NewWriter(&buf)
	for name, body := range map[string]string{
		"WebDriverAgentRunner-Runner.app/Info.plist":                                               info,
		"WebDriverAgentRunner-Runner.app/PlugIns/WebDriverAgentRunner.xctest/WebDriverAgentRunner": "x",
	} {
		f, err := w.Create(name)
		must(t, err)
		_, err = io.WriteString(f, body)
		must(t, err)
	}
	body := []byte("0123456789")
	f, err := w.CreateRaw(&zip.FileHeader{Name: "WebDriverAgentRunner-Runner.app/liar", Method: zip.Store,
		CRC32: crc32.ChecksumIEEE(body), CompressedSize64: uint64(len(body)), UncompressedSize64: 2})
	if err != nil {
		t.Fatalf("CreateRaw: %v", err)
	}
	_, err = f.Write(body)
	must(t, err)
	must(t, w.Close())
	path := filepath.Join(t.TempDir(), "wda.zip")
	write(t, path, buf.Bytes())
	if _, err := Stage(t.Context(), &Options{WDA: path, App: app, Port: 8100}, t.TempDir()); err == nil || !strings.Contains(err.Error(), "more than its declared 2 bytes") {
		t.Fatalf("Stage = %v", err)
	}
}
