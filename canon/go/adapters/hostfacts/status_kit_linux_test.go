package hostfacts

import (
	"fmt"
	"os"
	"path/filepath"
	"testing"
)

func TestSupervisorCmdlineNeedsTheScriptTheVerbAndTheExactSession(t *testing.T) {
	for _, tc := range []struct {
		cmdline string
		want    bool
	}{
		{"python3\x00/kit/stack/tools/frostline.py\x00_supervise\x00s1\x00", true},
		{"python3\x00/kit/stack/tools/frostline.py\x00--device\x00d1\x00_supervise\x00s1", true},
		{"python3\x00/kit/stack/tools/frostline.py\x00_supervise\x00s10\x00", false},
		{"python3\x00/kit/stack/tools/frostline.py\x00tap\x00s1\x00", false},
		{"python3\x00/kit/frostline.pyc\x00_supervise\x00s1\x00", false},
		{"sleep\x00_supervise s1 frostline.py\x00", false},
		{"", false},
	} {
		if got := SupervisorCmdline([]byte(tc.cmdline), "s1"); got != tc.want {
			t.Errorf("%q: %v", tc.cmdline, got)
		}
	}
}

func TestProcRunningRefusesZombiesAndTruncatedStat(t *testing.T) {
	for stat, want := range map[string]bool{
		"7 (python3) S 1 7": true, "7 (a) b) R 1": true, "7 (python3) Z 1": false, "7 (python3) X 1": false,
		"7 (python3)": false, "garbage": false,
	} {
		if got := procRunning([]byte(stat)); got != want {
			t.Errorf("%q: %v", stat, got)
		}
	}
	if l := SupervisorLiveness(os.Getpid(), "no-such-session"); !l.Running || l.Matches || l.BootID == "" {
		t.Fatalf("this process: %+v", l)
	}
	if l := SupervisorLiveness(0, "s1"); l.Running || l.Matches {
		t.Fatalf("pid 0: %+v", l)
	}
}

func TestReadProfilesSkipsBadFilesAndLinks(t *testing.T) {
	home := t.TempDir()
	dir := filepath.Join(home, "stack", "devices")
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	must(os.MkdirAll(dir, 0o700))
	must(os.WriteFile(filepath.Join(dir, "b.json"), []byte(`{"id":"b","name":"B","screen":{"points":[400,800],"scale":2}}`), 0o600))
	must(os.WriteFile(filepath.Join(dir, "a.json"), []byte(`{"id":"a","screen":{"points":[300,800]}}`), 0o600))
	must(os.WriteFile(filepath.Join(dir, "bad.json"), []byte(`{"id":"bad","screen":{"points":[10,10]}}`), 0o600))
	must(os.WriteFile(filepath.Join(dir, "junk.json"), []byte(`{`), 0o600))
	secret := filepath.Join(t.TempDir(), "x.json")
	must(os.WriteFile(secret, []byte(`{"id":"linked","screen":{"points":[500,900]}}`), 0o600))
	must(os.Symlink(secret, filepath.Join(dir, "linked.json")))
	got, err := ReadProfiles(home)
	if err != nil || len(got) != 2 || got[0].ID != "a" || got[1].ID != "b" || got[1].ScreenScale != 2 || got[0].SHA256 == "" {
		t.Fatalf("%+v %v", got, err)
	}
	if got, err := ReadProfiles(t.TempDir()); err != nil || len(got) != 0 {
		t.Fatalf("no directory: %+v %v", got, err)
	}
}

func TestKitReleaseReadsKitFilesThenCore(t *testing.T) {
	home := t.TempDir()
	stack := filepath.Join(home, "stack")
	if err := os.MkdirAll(stack, 0o700); err != nil {
		t.Fatal(err)
	}
	if KitRelease(home) != nil {
		t.Fatal("a release from nothing")
	}
	if err := os.WriteFile(filepath.Join(stack, "core.json"), []byte(`{"release":"canon4.37.6.1"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if r := KitRelease(home); r == nil || *r != "canon 4.37.6.1" {
		t.Fatalf("%v", r)
	}
	if err := os.WriteFile(filepath.Join(stack, "KIT-FILES.json"), []byte(`{"release":"x canon4.38 y"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if r := KitRelease(home); r == nil || *r != "canon 4.38" {
		t.Fatalf("%v", r)
	}
}

// More profiles than the work bound still answers, from the first maxProfiles files (REVIEW-1573 N4): never an error.
func TestReadProfilesPastTheBoundStillAnswers(t *testing.T) {
	home := t.TempDir()
	dir := filepath.Join(home, "stack", "devices")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	for i := range maxProfiles + 5 {
		body := fmt.Sprintf(`{"id":"p%04d","screen":{"points":[400,800]}}`, i)
		if err := os.WriteFile(filepath.Join(dir, fmt.Sprintf("p%04d.json", i)), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	got, err := ReadProfiles(home)
	if err != nil || len(got) != maxProfiles {
		t.Fatalf("%d %v", len(got), err)
	}
}
