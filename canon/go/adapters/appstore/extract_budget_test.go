//go:build linux

package appstore

import (
	"archive/zip"
	"bytes"
	"errors"
	"path/filepath"
	"strings"
	"testing"

	"frostline/domain/domaintest"
	"frostline/ports"
)

// The review of #1783 (B2): the archive budget was asked for the file's size only, so a few kilobytes of zeros could expand to
// the 4 GiB limit under the service's staging folder. The unpacked size is now counted per entry against a Grow the host
// answers with the caller's share, the box's share and the disk floor.

// ledger is a Grow that grants up to cap bytes and records what it was asked.
type ledger struct {
	cap, asked int64
	calls      int
}

func (l *ledger) grow(bytes int64) error {
	l.calls++
	l.asked += bytes
	if l.asked > l.cap {
		return ports.ErrNoRoom
	}
	return nil
}

func zeros(t *testing.T, name string, mib int) (zipped, tgz []byte) {
	t.Helper()
	body := make([]byte, mib<<20)
	var z bytes.Buffer
	zw := zip.NewWriter(&z)
	zipFile(t, zw, "Demo.app/Info.plist", plistXML)
	w, err := zw.CreateHeader(&zip.FileHeader{Name: "Demo.app/" + name, Method: zip.Deflate})
	if err != nil {
		t.Fatal(err)
	}
	_, _ = w.Write(body)
	if err = zw.Close(); err != nil {
		t.Fatal(err)
	}
	entries := []entry{{name: "Demo.app/Info.plist", body: plistXML}, {name: "Demo.app/" + name, body: string(body)}}
	return z.Bytes(), gzipped(t, tarBytes(t, entries))
}

func TestAnArchiveThatExpandsPastTheBudgetIsRefusedEarly(t *testing.T) {
	zipped, tgz := zeros(t, "Demo", 16)
	for shown, body := range map[string][]byte{"bomb.zip": zipped, "bomb.tar.gz": tgz} {
		t.Run(shown, func(t *testing.T) {
			if len(body) > 64<<10 {
				t.Fatalf("the archive is %d bytes: it should be small", len(body))
			}
			s := testStore(t)
			l := &ledger{cap: 4 << 20}
			_, err := s.Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, body)), Shown: shown, Grow: l.grow})
			e := refusal(t, err)
			if e.Class != "usage" || !strings.Contains(e.What, shown+" unpacks to more than this box has room for") || !strings.Contains(e.Step.Said("").Hint, "unpack it yourself") {
				t.Fatalf("got %+v", e)
			}
			if l.calls == 0 {
				t.Fatal("the budget was never asked")
			}
			if left, _ := filepath.Glob(filepath.Join(s.State, "tmp", "*")); len(left) != 0 {
				t.Fatalf("a refused archive left %v", left)
			}
		})
	}
}

func TestATarBombIsRefusedAtTheEntryThatCrossesTheLine(t *testing.T) {
	domaintest.NoneStarted(t)
	// 64 entries of 1 MiB each, with room for 3 MiB: the fourth is where it stops, and none after it is read.
	var entries []entry
	entries = append(entries, entry{name: "Demo.app/Info.plist", body: plistXML})
	for i := range 64 {
		entries = append(entries, entry{name: "Demo.app/f" + string(rune('a'+i%26)) + string(rune('a'+i/26)), body: string(make([]byte, 1<<20))})
	}
	body := gzipped(t, tarBytes(t, entries))
	l := &ledger{cap: 3 << 20}
	var seen int64
	s := testStore(t)
	grow := func(b int64) error { seen += b; return l.grow(b) }
	_, err := s.Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, body)), Shown: "bomb.tgz", Grow: grow})
	if e := refusal(t, err); e.Class != "usage" || !strings.Contains(e.What, "unpacks to more than this box has room for") {
		t.Fatalf("got %+v", err)
	}
	if l.asked > 3<<20+3<<20/2 {
		t.Fatalf("the budget was asked for %d bytes: a request must not run far ahead of what was read", l.asked)
	}
	if l.calls > 6 {
		t.Fatalf("%d requests: they must not be one per entry", l.calls)
	}
}

func TestAGoodArchiveIsCountedAtItsExpandedSize(t *testing.T) {
	zipped, tgz := zeros(t, "Demo", 2)
	for shown, body := range map[string][]byte{"ok.zip": zipped, "ok.tar.gz": tgz} {
		t.Run(shown, func(t *testing.T) {
			s := testStore(t)
			l := &ledger{cap: 1 << 30}
			st, err := s.Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, body)), Shown: shown, Grow: l.grow})
			if err != nil {
				t.Fatal(err)
			}
			_ = st.Close()
			want := int64(2<<20) + int64(len(plistXML))
			if l.asked < want || l.asked > want+want/2+4<<20 {
				t.Fatalf("asked for %d bytes, the archive expands to %d", l.asked, want)
			}
		})
	}
}

func TestABudgetFailureThatIsNotLackOfRoomIsNotTheCallers(t *testing.T) {
	_, tgz := zeros(t, "Demo", 1)
	boom := errors.New("statfs failed")
	_, err := testStore(t).Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, tgz)), Shown: "x.tgz", Grow: func(int64) error { return boom }})
	var refused *ports.AppError
	if errors.As(err, &refused) || !errors.Is(err, boom) {
		t.Fatalf("got %v", err)
	}
}

func TestAZipEntryLongerThanItSaidIsRefused(t *testing.T) {
	// The directory says 5 bytes; the data holds more. The count was made from the directory, so the entry is cut off.
	var b bytes.Buffer
	zw := zip.NewWriter(&b)
	zipFile(t, zw, "Demo.app/Info.plist", plistXML)
	w, err := zw.CreateHeader(&zip.FileHeader{Name: "Demo.app/Demo", Method: zip.Store})
	if err != nil {
		t.Fatal(err)
	}
	_, _ = w.Write([]byte("hello, this is more than five bytes"))
	_ = zw.Close()
	raw := b.Bytes()
	// shrink the declared sizes of Demo in both the local header and the central directory
	at := bytes.Index(raw, []byte("Demo.app/Demo"))
	for _, sig := range [][]byte{[]byte("PK\x03\x04"), []byte("PK\x01\x02")} {
		for i := 0; i+4 < len(raw); i++ {
			if !bytes.Equal(raw[i:i+4], sig) {
				continue
			}
			nameAt := i + 30
			sizeAt := i + 22
			if bytes.Equal(sig, []byte("PK\x01\x02")) {
				nameAt, sizeAt = i+46, i+24
			}
			if bytes.HasPrefix(raw[nameAt:], []byte("Demo.app/Demo")) && at > 0 {
				raw[sizeAt], raw[sizeAt+1], raw[sizeAt+2], raw[sizeAt+3] = 5, 0, 0, 0
			}
		}
	}
	s := testStore(t)
	l := &ledger{cap: 1 << 30}
	_, err = s.Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, raw)), Shown: "liar.zip", Grow: l.grow})
	if err == nil {
		t.Fatal("staged")
	}
	if e := refusal(t, err); !strings.HasPrefix(e.What, "Cannot unpack the app archive") {
		t.Fatalf("got %+v", e)
	}
}

func TestATreeUploadIsNotCountedTwice(t *testing.T) {
	// A folder tar is bounded by its own size (the host reserved it): Grow is for archive files only.
	l := &ledger{cap: 0}
	s := testStore(t)
	st, err := s.Stage(t.Context(), ports.AppStage{Copy: copyOf(tarOf(t, goodApp())), Root: "Demo.app", Shown: "Demo.app", Tree: true, Grow: l.grow})
	if err != nil {
		t.Fatal(err)
	}
	_ = st.Close()
	if l.calls != 0 {
		t.Fatalf("%d requests", l.calls)
	}
}

// A folder's files, folders and links are told before one of them is written, and a refusal there is Stage's own answer.
func TestAFoldersEntriesAreAdmittedBeforeItIsWritten(t *testing.T) {
	s := testStore(t)
	full := errors.New("full")
	asked, written := 0, []string(nil)
	stage := func(answer error) (ports.StagedApp, error) {
		return s.Stage(t.Context(), ports.AppStage{Copy: copyOf(tarOf(t, goodApp())), Root: "Demo.app", Shown: "Demo.app", Tree: true, Admit: func(entries int) error {
			asked = entries
			written, _ = filepath.Glob(filepath.Join(s.State, "tmp", "*", "in", "*"))
			return answer
		}})
	}
	if _, err := stage(full); !errors.Is(err, full) || asked != 4 || len(written) != 0 { // Info.plist, Demo, Res, Res/a.txt
		t.Fatalf("got %v, asked for %d entries with %v written", err, asked, written)
	}
	if left, _ := filepath.Glob(filepath.Join(s.State, "tmp", "*")); len(left) != 0 {
		t.Fatalf("a refused folder left %v", left)
	}
	st, err := stage(nil)
	if err != nil {
		t.Fatal(err)
	}
	_ = st.Close()
}
