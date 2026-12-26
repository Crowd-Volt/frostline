package rn

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"

	"frostline/domain/nextstep"
)

type packed struct {
	tar.Header
	body string
}

func tarOf(t *testing.T, entries ...packed) []byte {
	t.Helper()
	var out bytes.Buffer
	zip := gzip.NewWriter(&out)
	pack := tar.NewWriter(zip)
	for i := range entries {
		entry := &entries[i]
		entry.Size = int64(len(entry.body))
		if entry.Typeflag == 0 {
			entry.Typeflag = tar.TypeReg
		}
		if err := pack.WriteHeader(&entry.Header); err != nil {
			t.Fatal(err)
		}
		_, _ = io.WriteString(pack, entry.body)
	}
	_, _ = pack.Close(), zip.Close()
	return out.Bytes()
}

func tarGz(t *testing.T, files map[string]string) []byte {
	t.Helper()
	var entries []packed
	for name, text := range files {
		entries = append(entries, packed{tar.Header{Name: "./" + name, Mode: 0o644}, text})
	}
	return tarOf(t, entries...)
}

func TestUnpackIntoKeepsFilesLinksAndModes(t *testing.T) {
	dir := t.TempDir()
	archive := tarOf(t, packed{tar.Header{Name: "./", Typeflag: tar.TypeDir}, ""}, packed{tar.Header{Name: "./Expo Go", Mode: 0o755}, "program"},
		packed{tar.Header{Name: "Frameworks/A.framework/Versions/1/A", Mode: 0o644}, "library"},
		packed{tar.Header{Name: "Frameworks/A.framework/A", Linkname: "Versions/1/A", Typeflag: tar.TypeSymlink}, ""})
	if err := unpackInto(bytes.NewReader(archive), dir); err != nil {
		t.Fatal(err)
	}
	info, err := os.Stat(filepath.Join(dir, "Expo Go"))
	if err != nil || info.Mode().Perm()&0o100 == 0 {
		t.Errorf("the program: %v %v", info, err)
	}
	if data, _ := os.ReadFile(filepath.Join(dir, "Frameworks", "A.framework", "A")); string(data) != "library" { //nolint:gosec // the test's own file
		t.Errorf("through the link: %q", data)
	}
}

// No name and no link in the archive leads out of the folder it is unpacked in.
func TestUnpackIntoRefusesWhatLeadsOut(t *testing.T) {
	outside := t.TempDir()
	for name, entries := range map[string][]packed{
		"a parent":            {{tar.Header{Name: "../../escaped", Mode: 0o644}, "x"}},
		"an absolute name":    {{tar.Header{Name: outside + "/abs", Mode: 0o644}, "x"}},
		"a link to a folder":  {{tar.Header{Name: "d", Linkname: outside, Typeflag: tar.TypeSymlink}, ""}, {tar.Header{Name: "d/through", Mode: 0o644}, "x"}},
		"a link to a file":    {{tar.Header{Name: "Info.plist", Linkname: "/etc/hostname", Typeflag: tar.TypeSymlink}, ""}},
		"a link up and out":   {{tar.Header{Name: "a/b", Linkname: "../../x", Typeflag: tar.TypeSymlink}, ""}},
		"a file twice, later": {{tar.Header{Name: "a", Mode: 0o644}, "x"}, {tar.Header{Name: "a", Mode: 0o644}, "y"}},
	} {
		dir := filepath.Join(t.TempDir(), "one", "two")
		if err := os.MkdirAll(dir, 0o700); err != nil {
			t.Fatal(err)
		}
		err := unpackInto(bytes.NewReader(tarOf(t, entries...)), dir)
		left, _ := os.ReadDir(outside)
		_, escaped := os.Lstat(filepath.Join(dir, "..", "..", "escaped"))
		if err == nil || len(left) > 0 || escaped == nil {
			t.Errorf("%s: %v, outside: %v", name, err, left)
		}
	}
}

// What a person reads when the file is not what it should be, and nothing of it is left or added.
func TestRnUpSaysWhatIsWrongWithTheDownload(t *testing.T) {
	good := tarGz(t, map[string]string{"Info.plist": strings.Repeat("x", 200_000)})
	limit, most, files := expoGoUnpacked, expoGoMaxBytes, expoGoFiles
	t.Cleanup(func() { expoGoUnpacked, expoGoMaxBytes, expoGoFiles = limit, most, files })
	many := map[string]string{}
	for i := range 9 {
		many["f"+strconv.Itoa(i)] = ""
	}
	for _, c := range []struct {
		name, want string
		body       []byte
		limits     [3]int64 // unpacked, fetched, files
		missing    int
	}{
		{"the sign-in page of a network", "sign-in page", []byte("<html>sign in</html>"), [3]int64{limit, most, 100}, 0},
		{"half of it", "broke off", good[:len(good)/2], [3]int64{limit, most, 100}, 0},
		{"all of the app, and not all that was announced", "broke off", good, [3]int64{limit, most, 100}, 10},
		{"nothing", "sign-in page", nil, [3]int64{limit, most, 100}, 0},
		{"more than it may become", "larger than 0 MB or 100 files", good, [3]int64{1000, most, 100}, 0},
		{"more files than it may hold", "larger than 4096 MB or 8 files", tarGz(t, many), [3]int64{limit, most, 8}, 0},
		{"more than may come", "larger than the 0 MB this fetches", good, [3]int64{limit, 100, 100}, 0},
	} {
		x := newFakeExpo(t)
		x.archive, x.missing = c.body, c.missing
		expoGoUnpacked, expoGoMaxBytes, expoGoFiles = c.limits[0], c.limits[1], int(c.limits[2])
		result, code := x.up(t)
		left, _ := filepath.Glob(filepath.Join(os.Getenv("XDG_STATE_HOME"), "frostline", "rn", "expo-go-*"))
		if code != 1 || !strings.Contains(text(result, "message"), c.want) || x.file("app.log") != "" || len(left) > 0 {
			t.Errorf("%s: %v (%d), left %v", c.name, result, code, left)
		}
	}
}

func TestExpoAnswersComeOverHTTPSOnly(t *testing.T) {
	plain := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { _, _ = io.WriteString(w, "plain") }))
	t.Cleanup(plain.Close)
	secure := httptest.NewTLSServer(http.RedirectHandler(plain.URL+"/go.tar.gz", http.StatusFound))
	t.Cleanup(secure.Close)
	old := expoClient
	expoClient = secure.Client()
	t.Cleanup(func() { expoClient = old })
	if body, err := expoFetch(t.Context(), secure.URL); err == nil || !strings.Contains(err.Error(), "not https") {
		t.Errorf("%q %v", body, err)
	}
}

// The checksum is remembered by the whole command, not only by its helper: the second download of a version must be the same file.
func TestRnUpRefusesOtherBytesUnderAKnownVersion(t *testing.T) {
	x := newFakeExpo(t)
	if result, code := x.up(t); code != 0 {
		t.Fatalf("answer %v (%d)", result, code)
	}
	x.run(t, "down")
	for _, name := range []string{"apps.json", "app.log"} { // Expo Go was removed from the apps
		if err := os.Remove(filepath.Join(x.dir, name)); err != nil && !os.IsNotExist(err) {
			t.Fatal(err)
		}
	}
	x.archive = tarGz(t, map[string]string{"Info.plist": "<plist/>", "Expo Go": "another binary"})
	result, code := x.up(t)
	if code != 1 || x.fetched != 2 || !strings.Contains(text(result, "message"), "is not the file that was fetched before") || x.file("app.log") != "" {
		t.Fatalf("answer %v (%d), %d downloads, app add %q", result, code, x.fetched, x.file("app.log"))
	}
}

func TestRememberExpoGo(t *testing.T) {
	path, sum := filepath.Join(t.TempDir(), "expo-go.json"), strings.Repeat("a", 64)
	remember := func(version, sum string) error {
		return rememberExpoGo(t.Context(), path, &expoGo{Version: version, SHA256: sum})
	}
	for i := range 40 { // more than the 4096 bytes of the other state files
		if err := remember("58.0."+strconv.Itoa(i), sum); err != nil {
			t.Fatal(err)
		}
	}
	if err := remember("58.0.0", "bb"); err == nil || !strings.Contains(err.Error(), "it was "+sum) {
		t.Fatalf("other bytes: %v", err)
	}
	if err := remember("58.0.0", sum); err != nil {
		t.Fatalf("the same bytes: %v", err)
	}
	var all sync.WaitGroup
	for i := range 20 {
		all.Go(func() { _ = remember("59.0."+strconv.Itoa(i), sum) })
	}
	all.Wait()
	if kept, err := readPrivate(path, expoGoMemoryByte); strings.Count(kept, "sha256") != 60 {
		t.Errorf("%d of 60 versions kept (%v)", strings.Count(kept, "sha256"), err)
	}
	writeFile(t, path, `{"58.0.0":`)
	if err := remember("58.0.0", "bb"); err == nil || !strings.Contains(err.Error(), "cannot be read") {
		t.Errorf("a memory that cannot be read: %v", err)
	}
}

func TestCompareNative(t *testing.T) {
	have := map[string]bool{"RNSVG": true, "ExpoMediaLibrary": true, "ExpoCrypto": true, "expo-splash-screen": true}
	native := map[string][]string{
		"react-native-svg": {"RNSVG"}, "expo-splash-screen": {"ExpoSplashScreen"}, "expo-dev-menu": {"expo-dev-menu"},
		"react-native-get-random-values": {"react-native-get-random-values"}, "expo-media-library": {"ExpoMediaLibrary", "ExpoMediaLibraryImageLoader"},
		"@sentry/react-native": {"RNSentry"}, "react-native-mmkv": {"NitroMmkv"},
	}
	version := func(string) string { return "1.0.0" }
	missing, partly := compareNative(have, native, version)
	if !slices.Equal(missing, []string{"react-native-mmkv"}) || !slices.Equal(partly, []string{"@sentry/react-native", "expo-media-library"}) {
		t.Errorf("missing %v, partly %v", missing, partly)
	}
	delete(have, "ExpoCrypto") // an SDK whose Expo Go has not what the package uses there
	if missing, _ = compareNative(have, native, version); !slices.Contains(missing, "react-native-get-random-values") {
		t.Errorf("missing %v", missing)
	}
}

func TestInstallLineIsTheProjectsOwnTool(t *testing.T) {
	top := t.TempDir()
	project := filepath.Join(top, "apps", "phone")
	if err := os.MkdirAll(project, 0o700); err != nil {
		t.Fatal(err)
	}
	for _, c := range [][2]string{{"", "npm install"}, {"pnpm-lock.yaml", "pnpm install"}, {"apps/phone/yarn.lock", "yarn install"}} {
		if c[0] != "" {
			writeFile(t, filepath.Join(top, c[0]), "")
		}
		if got := installer(project) + " install"; got != c[1] {
			t.Errorf("with %q: %s", c[0], got)
		}
	}
}

func TestAnewIsTheWholeCommand(t *testing.T) {
	e, o := &Env{Device: "second"}, &Options{App: "My App", Forward: []int{3000}, WaitFor: "it's up", Minutes: 90, Port: 8082}
	const whole = `frostline --device second rn up 'My App' --port 8082 --forward 3000 --wait-for 'it'"'"'s up' --minutes 90`
	if got := e.said(o, anew().Hint("first")); got.Next != whole || got.Hint != "first" {
		t.Errorf("%+v", got)
	}
	if got := e.said(o, nextstep.Frostline("rn", "down").Or(anew(), nextstep.Frostline("rn", "up", "Other"))); got.Next != "frostline --device second rn down" ||
		!slices.Equal(got.Or, []string{whole, "frostline --device second rn up Other"}) {
		t.Errorf("%+v", got)
	}
	if got := e.said(nil, anew()); got.Next != "frostline --device second rn up" {
		t.Errorf("%+v", got)
	}
	if got := new(Env).said(&Options{Minutes: 60, Port: 8081}, anew()); got.Next != "frostline rn up" {
		t.Errorf("%+v", got)
	}
}
