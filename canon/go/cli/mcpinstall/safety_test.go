package mcpinstall

import (
	"errors"

	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/cli/frontdocs"
	"frostline/domain/nextstep"
)

// refused runs the command, wants it refused with these words, and returns the next step it names.
func (l *laptop) refused(t *testing.T, args []string, wants ...string) (next string) {
	t.Helper()
	_, err := l.run(t, args...)
	var refusal *frontdocs.Refusal
	if !errors.As(err, &refusal) {
		t.Fatalf("%v: not refused: %v", args, err)
	}
	for _, want := range wants {
		if !strings.Contains(refusal.Message, want) {
			t.Errorf("the refusal lacks %q: %s", want, refusal.Message)
		}
	}
	return refusal.Next.Said("").Next
}

// tree is every name under home with its mode, owner, group and bytes.
func tree(t *testing.T, home string) []string {
	t.Helper()
	var found []string
	err := filepath.WalkDir(home, func(path string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		info, err := entry.Info()
		if err != nil {
			return err
		}
		uid, gid := owner(t, path)
		line := strings.Join([]string{strings.TrimPrefix(path, home), info.Mode().String(), id(uid), id(gid)}, " ")
		if info.Mode().IsRegular() {
			data, err := os.ReadFile(path) //nolint:gosec // under the test's own folder
			if err != nil {
				return err
			}
			line += " " + string(data)
		}
		found = append(found, line)
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	return found
}

func id(n uint32) string { return strconv.FormatUint(uint64(n), 10) }

func owner(t *testing.T, path string) (uint32, uint32) {
	t.Helper()
	info, err := os.Lstat(path)
	if err != nil {
		t.Fatal(err)
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok {
		t.Fatalf("no owner for %s", path)
	}
	return stat.Uid, stat.Gid
}

func needNotRoot(t *testing.T) {
	t.Helper()
	if os.Geteuid() == 0 {
		t.Skip("root ignores file modes and owns the test's folders")
	}
}

// `sudo -E frostline mcp install`: root, with the user's HOME. Nothing may be read into a plan, made or replaced.
func TestUnderSudoWithTheUsersHomeNothingIsWritten(t *testing.T) {
	needNotRoot(t)
	for name, rootsHome := range map[string]func(string) func() (string, error){
		"the account database's answer": func(string) func() (string, error) { return nil },
		"root's home is elsewhere":      func(string) func() (string, error) { return func() (string, error) { return "/", nil } },
		"root's home, but not root's":   func(home string) func() (string, error) { return func() (string, error) { return home, nil } },
		"root's home cannot be found": func(string) func() (string, error) {
			return func() (string, error) { return "", errors.New("no account") }
		},
	} {
		t.Run(name, func(t *testing.T) {
			l := newLaptop(t)
			l.put(t, ".claude.json", "{}\n")
			l.put(t, ".cursor/mcp.json", "{}\n")
			before := tree(t, l.home)
			l.euid, l.rootsHome = func() int { return 0 }, rootsHome(l.home)
			for want, args := range map[string][]string{"--client claude --client cursor --device sam": {"--client", "claude", "--client", "cursor"},
				"--device sam --dry-run": {"--dry-run"}, "--client codex --device sam": {"--client", "codex"}} {
				if next := l.refused(t, args, "run frostline mcp install as yourself, not with sudo", "Nothing was written"); next != "frostline --context box1 mcp install "+want {
					t.Errorf("next: %q", next)
				}
			}
			if after := tree(t, l.home); !slices.Equal(before, after) {
				t.Fatalf("changed:\n%q\n%q", before, after)
			}
		})
	}
}

// Root in its own home installs for root, unless CODEX_HOME or CLAUDE_CONFIG_DIR names another user's folder. "/" stands in
// for root's home: it is root's, and a dry run writes nothing there.
func TestRootInItsOwnHomeMayInstallButNotIntoAnothersFolder(t *testing.T) {
	needNotRoot(t)
	for _, name := range []string{"/.codex", "/.claude", "/.claude.json"} {
		if exists(name) {
			t.Skip(name + " exists")
		}
	}
	l := newLaptop(t)
	theirs := l.home
	l.env["HOME"] = "/"
	l.euid, l.rootsHome = func() int { return 0 }, func() (string, error) { return "/", nil }
	l.ok(t, "--client", "codex", "--client", "claude", "--dry-run")
	for key, client := range map[string]string{"CODEX_HOME": "codex", "CLAUDE_CONFIG_DIR": "claude"} {
		l.env[key] = filepath.Join(theirs, client)
		_ = l.refused(t, []string{"--client", client, "--dry-run"}, theirs+" is not root's folder", "not with sudo")
	}
}

// The reviewer's repro, as root (go test -c, then run the binary with sudo): a user's HOME with their 0600 configs. The
// command refuses; and a replacement made by root keeps the user's owner and group.
func TestAsRootTheUsersFilesStayTheirs(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("needs root")
	}
	const nobody = 65534
	l := newLaptop(t)
	l.put(t, ".claude.json", "{}\n")
	l.put(t, ".cursor/mcp.json", "{}\n")
	for _, name := range []string{"", ".claude.json", ".cursor", ".cursor/mcp.json"} {
		if err := os.Chown(filepath.Join(l.home, name), nobody, nobody); err != nil {
			t.Fatal(err)
		}
	}
	before := tree(t, l.home)
	_ = l.refused(t, []string{"--client", "cursor", "--client", "claude"}, "not with sudo")
	if after := tree(t, l.home); !slices.Equal(before, after) {
		t.Fatalf("changed:\n%q\n%q", before, after)
	}
	to := file{folder: l.home, name: ".claude.json"}
	old, err := to.read()
	if err != nil {
		t.Fatal(err)
	}
	if err = stageAndCommit(to, old, []byte(`{"new": 1}`)); err != nil {
		t.Fatal(err)
	}
	if uid, gid := owner(t, to.path()); uid != nobody || gid != nobody || l.get(t, ".claude.json") != `{"new": 1}` {
		t.Fatalf("owner %d:%d %s", uid, gid, l.get(t, ".claude.json"))
	}
}

func TestAReplacedConfigKeepsItsGroup(t *testing.T) {
	needNotRoot(t)
	groups, err := os.Getgroups()
	if err != nil {
		t.Fatal(err)
	}
	other := slices.IndexFunc(groups, func(g int) bool { return g != os.Getegid() })
	if other < 0 {
		t.Skip("this account has one group")
	}
	l := newLaptop(t)
	path := l.put(t, ".cursor/mcp.json", "{}\n")
	if err = os.Chown(path, -1, groups[other]); err != nil {
		t.Skip(err)
	}
	l.ok(t, "--client", "cursor")
	uid, gid := owner(t, path)
	if int(uid) != os.Geteuid() || int(gid) != groups[other] || !isOurs(server(t, l.get(t, ".cursor/mcp.json"))) {
		t.Fatalf("owner %d:%d, want group %d", uid, gid, groups[other])
	}
}

// The kernel refuses to give a file away: the original must stay.
func TestAnOwnerThatCannotBeKeptLeavesTheOriginal(t *testing.T) {
	needNotRoot(t)
	l := newLaptop(t)
	l.put(t, ".cursor/mcp.json", "{}\n")
	before := tree(t, l.home)
	to := file{folder: filepath.Join(l.home, ".cursor"), name: "mcp.json"}
	old, err := to.read()
	if err != nil {
		t.Fatal(err)
	}
	old.uid = 0
	if err = stageAndCommit(to, old, []byte("ours")); err == nil || !errors.Is(err, syscall.EPERM) || !strings.Contains(err.Error(), "cannot keep its owner and group (0:") {
		t.Fatalf("%v", err)
	}
	if after := tree(t, l.home); !slices.Equal(before, after) {
		t.Fatalf("changed:\n%q\n%q", before, after)
	}
}

func TestAReadOnlyOrHardLinkedConfigIsRefused(t *testing.T) {
	for name, lock := range map[string]func(path string) error{
		"is read-only (mode 0444)": func(path string) error { return os.Chmod(path, 0o444) }, //nolint:gosec // the test locks its own file
		"has another hard link":    func(path string) error { return os.Link(path, path+".other") },
	} {
		for config, client := range map[string]string{".cursor/mcp.json": "cursor", ".codex/config.toml": "codex"} {
			t.Run(client+" "+name, func(t *testing.T) {
				l := newLaptop(t)
				if err := lock(l.put(t, config, "")); err != nil {
					t.Fatal(err)
				}
				before := tree(t, l.home)
				for _, args := range [][]string{{"--client", "claude", "--client", client}, {"--client", client, "--dry-run"}} {
					_ = l.refused(t, args, filepath.Join(l.home, config)+" "+name, "Nothing was written", "To add the server yourself", front)
				}
				if after := tree(t, l.home); !slices.Equal(before, after) {
					t.Fatalf("changed:\n%q\n%q", before, after)
				}
			})
		}
	}
}

func TestAReadOnlyConfigThatNeedsNoChangeIsFine(t *testing.T) {
	l := newLaptop(t)
	l.ok(t, "--client", "cursor")
	if err := os.Chmod(filepath.Join(l.home, ".cursor", "mcp.json"), 0o400); err != nil {
		t.Fatal(err)
	}
	if out := l.ok(t, "--client", "cursor"); !strings.Contains(out, "Cursor: unchanged (~/.cursor/mcp.json)") {
		t.Fatalf("%s", out)
	}
}

func TestAReadOnlySkillIsLeftAndReported(t *testing.T) {
	l := newLaptop(t)
	path := l.put(t, ".claude/skills/frostline/SKILL.md", "mine\n")
	if err := os.Chmod(path, 0o444); err != nil { //nolint:gosec // the test locks its own file
		t.Fatal(err)
	}
	out := l.ok(t, "--client", "claude")
	if !strings.Contains(out, "Claude Code skill: skipped ") || !strings.Contains(out, "is read-only") || l.get(t, ".claude/skills/frostline/SKILL.md") != "mine\n" ||
		!isOurs(server(t, l.get(t, ".claude.json"))) {
		t.Fatalf("%s", out)
	}
}

// Opening a FIFO to read it waits for a writer. None comes here, so a command that did would hang.
func TestAFIFOIsRefusedWithoutWaitingForIt(t *testing.T) {
	fifo := func(t *testing.T, l *laptop, name string) {
		t.Helper()
		path := filepath.Join(l.home, name)
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := syscall.Mkfifo(path, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	within := func(t *testing.T, run func() (string, error)) (string, error) {
		t.Helper()
		type answer struct {
			err error
			out string
		}
		done := make(chan answer, 1)
		go func() {
			out, err := run()
			done <- answer{err, out}
		}()
		select {
		case a := <-done:
			return a.out, a.err
		case <-time.After(20 * time.Second):
			t.Fatal("the command waits on the FIFO")
			return "", nil
		}
	}
	for name, want := range map[string]string{".cursor/mcp.json": "mcp.json is not a regular file", ".cursor": ".cursor is not a folder"} {
		t.Run(name, func(t *testing.T) {
			l := newLaptop(t)
			fifo(t, l, name)
			_, err := within(t, func() (string, error) { return l.run(t, "--client", "cursor") })
			if err == nil || !strings.Contains(err.Error(), want) {
				t.Fatalf("%v", err)
			}
		})
	}
	t.Run("through a link", func(t *testing.T) {
		l := newLaptop(t)
		fifo(t, l, ".cursor/pipe")
		if err := os.Symlink("pipe", filepath.Join(l.home, ".cursor", "mcp.json")); err != nil {
			t.Fatal(err)
		}
		if _, err := within(t, func() (string, error) { return l.run(t, "--client", "cursor") }); err == nil || !strings.Contains(err.Error(), "is not a regular file") {
			t.Fatalf("%v", err)
		}
	})
	t.Run("the skill", func(t *testing.T) {
		l := newLaptop(t)
		fifo(t, l, ".claude/skills/frostline/SKILL.md")
		out, err := within(t, func() (string, error) { return l.run(t, "--client", "claude") })
		if err != nil || !strings.Contains(out, "Claude Code skill: skipped ") {
			t.Fatalf("%v %s", err, out)
		}
	})
}

// A folder that cannot be written is found when the new files are staged, before any file is replaced; what staging made
// is removed again.
func TestOneFileThatCannotBeWrittenLeavesAllOfThem(t *testing.T) {
	needNotRoot(t)
	l := newLaptop(t)
	l.put(t, ".codex/config.toml", "model = \"x\"\n")
	l.put(t, ".cursor/.keep", "")
	locked := filepath.Join(l.home, ".cursor")
	if err := os.Chmod(locked, 0o500); err != nil { //nolint:gosec // the test locks its own folder
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(locked, 0o700) }) //nolint:gosec // and unlocks it for the cleanup
	before := tree(t, l.home)
	// claude has nothing here yet: its folders are made while staging
	_ = l.refused(t, []string{"--client", "claude", "--client", "codex", "--client", "cursor"}, "could not write", "mcp.json", "permission denied", "Nothing was written")
	if after := tree(t, l.home); !slices.Equal(before, after) {
		t.Fatalf("changed:\n%q\n%q", before, after)
	}
}

func TestFoldersMadeForAFailedRunAreRemovedAlsoOutsideTheHome(t *testing.T) {
	needNotRoot(t)
	l := newLaptop(t)
	l.env["CODEX_HOME"] = filepath.Join(l.home, "a", "b", "codex")
	l.put(t, ".cursor/.keep", "")
	locked := filepath.Join(l.home, ".cursor")
	if err := os.Chmod(locked, 0o500); err != nil { //nolint:gosec // the test locks its own folder
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(locked, 0o700) }) //nolint:gosec // and unlocks it for the cleanup
	_ = l.refused(t, []string{"--client", "codex", "--client", "cursor"}, "Nothing was written")
	l.missing(t, "a")
}

func staging(t *testing.T, l *laptop, names ...string) []*staged {
	t.Helper()
	ready := make([]*staged, 0, len(names))
	for _, name := range names {
		l.put(t, name, "old")
		to := file{folder: l.home, name: name}
		old, err := to.read()
		if err != nil {
			t.Fatal(err)
		}
		s, err := to.stage(old, []byte("new"))
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(s.discard)
		ready = append(ready, s)
	}
	return ready
}

func TestAFileChangedWhileStagingStopsEveryRename(t *testing.T) {
	l := newLaptop(t)
	var writes []write
	for _, name := range []string{"one", "two"} {
		l.put(t, name, "old")
		to := file{folder: l.home, name: name}
		old, err := to.read()
		if err != nil {
			t.Fatal(err)
		}
		writes = append(writes, write{to: to, old: old, data: []byte("new")})
	}
	l.put(t, "two", "another program's")
	if err := apply(writes, nextstep.Step{}); err == nil || !strings.Contains(err.Error(), "changed while this command ran") || !strings.Contains(err.Error(), "Nothing was written") {
		t.Fatalf("%v", err)
	}
	left, err := os.ReadDir(l.home)
	if err != nil || len(left) != 2 || l.get(t, "one") != "old" || l.get(t, "two") != "another program's" {
		t.Fatalf("%v %v %q", left, err, l.get(t, "one"))
	}
}

// No rename covers two files: one that fails after another went through is reported file by file.
func TestARenameThatFailsSaysWhichFilesWereWritten(t *testing.T) {
	l := newLaptop(t)
	ready := staging(t, l, "one", "two", "three")
	if err := os.Remove(filepath.Join(l.home, ready[1].temp)); err != nil {
		t.Fatal(err)
	}
	err := commit(ready, nextstep.Step{})
	want := "Written: " + filepath.Join(l.home, "one") + ". Not written: " + filepath.Join(l.home, "two") + ", " + filepath.Join(l.home, "three")
	if err == nil || !strings.Contains(err.Error(), want) {
		t.Fatalf("%v", err)
	}
	if l.get(t, "one") != "new" || l.get(t, "two") != "old" || l.get(t, "three") != "old" {
		t.Fatal("the report is not what happened")
	}
}

func TestJSONKeepsCRLFLineEnds(t *testing.T) {
	for name, before := range map[string]string{
		"no mcpServers": "{\r\n  \"a\": 1\r\n}\r\n",
		"no entry":      "{\r\n  \"mcpServers\": {\r\n    \"other\": {}\r\n  }\r\n}\r\n",
		"old entry":     "{\r\n  \"mcpServers\": {\r\n    \"frostline\": {\r\n      \"command\": \"old\",\r\n      \"timeout\": 5,\r\n      \"x\": [\r\n        1\r\n      ]\r\n    }\r\n  }\r\n}\r\n",
		"empty object":  "{}\r\n",
	} {
		t.Run(name, func(t *testing.T) {
			l := newLaptop(t)
			l.put(t, ".cursor/mcp.json", before)
			l.ok(t, "--client", "cursor")
			got := l.get(t, ".cursor/mcp.json")
			if bare := strings.ReplaceAll(got, "\r\n", ""); strings.ContainsAny(bare, "\r\n") || !isOurs(server(t, got)) && name != "old entry" {
				t.Fatalf("%q", got)
			}
			if out := l.ok(t, "--client", "cursor"); !strings.Contains(out, "Cursor: unchanged (~/.cursor/mcp.json)") || l.get(t, ".cursor/mcp.json") != got {
				t.Fatalf("second run: %s", out)
			}
		})
	}
}

// Python's tomllib accepts every accepted line here and none of the refused ones.
func TestTOMLIsCheckedLineByLine(t *testing.T) {
	for _, good := range []string{
		`a = "x\"\\\b\t\n\f\r\u00e9\U0001F600"`, `a = 'C:\no\escape'`, "a = \"\"\"\n\"\" \\\n   x\"\"\"\"\"", "a = '''\n''x'''''", `a = ""`,
		"a = 1_000", "a = -0", "a = +17", "a = 0xDEAD_beef", "a = 0o755", "a = 0b1010", "a = 3.14", "a = -0.5e-3", "a = 6E+2_0",
		"a = inf", "a = -nan", "a = true", "a = 1979-05-27", "a = 07:32:00", "a = 00:32:00.999999", "a = 1979-05-27T07:32:00Z",
		"a = 1979-05-27 07:32:00.5-07:00", "a = 1979-05-27t07:32:00z # when", "a = 1979-05-27 # day", "a = []", "a = [1, 2,]",
		"a = [\n  # c\n  [\"]\", '['],\n  { b = 1 },\n]", "a = {}", `a = { b.c = "d", "e f" = [1], g = {} }`, "a = { b = [\n1,\n] }",
		`"a\u0041" . 'b\' = 1`, `"" = 1`, "[ a . \"b c\" ]\n[[ d ]]\nk=1#c",
	} {
		if _, err := statements([]byte(good + "\n")); err != nil {
			t.Errorf("refused %q: %v", good, err)
		}
	}
	for _, bad := range []string{
		`a = "x" "y"`, `a = "x" y`, `k = "v" [mcp_servers.frostline]`, "a = 1 2", "a = 1, 2", "a = [1 2]", "a = [1,,2]", "a = [,]",
		"a = { b = 1 c = 2 }", "a = { b = 1, }", "a = {\nb = 1 }", "a = { b }", "a = x", "a = True", "a = 01", "a = 1__0", "a = _1",
		"a = 1.", "a = .5", "a = 0x", "a = -0x1", "a = 1e", "a = 1979-13-01", "a = 1979-02-30", "a = 24:00:00", "a = 07:32",
		"a = 1979-05-27 07", `a = "\q"`, `a = "\x41"`, `a = "\u12"`, `a = "\uD800"`, `a = "x\`, `"\q" = 1`, "a = \"\x01\"",
		"a = \"b\rc\"", "# \x00", "a = 1 # \x7f", "a = \"\"\"x\"\"\"\"\"\"", `"""a""" = 1`, "a = \"x\"y", "a = []]", "a b = 1",
		"a = = 1", "a =", "[a] b", "[a]]", "[]", "[[a]", "a = 1\rb = 2", "a = " + strings.Repeat("[", 4000) + strings.Repeat("]", 4000),
	} {
		if _, err := statements([]byte(bad + "\n")); err == nil {
			t.Errorf("accepted %.80q", bad)
		}
	}
}

func TestAMalformedTOMLFileIsRefusedNotAppendedTo(t *testing.T) {
	l := newLaptop(t)
	before := "model = \"x\"\na = \"x\" \"y\"\n"
	l.put(t, ".codex/config.toml", before)
	_ = l.refused(t, []string{"--client", "codex"}, "has text after a statement (the statement on line 2)", "Nothing was written", "[mcp_servers.frostline]")
	if l.get(t, ".codex/config.toml") != before {
		t.Fatal("written")
	}
}
