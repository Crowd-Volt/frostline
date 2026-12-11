package ax_test

import (
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"

	"frostline/adapters/ax"
)

// The observer's half of a command its caller may give up on (S1 SEC-REV-2529) is Objective-C that cannot run on the host, but
// its decisions are plain C between `BEGIN claim_pure` and `END claim_pure` in text_input.m: this test compiles exactly that
// region into a small program and runs it against a folder. The Objective-C around it is pinned as text.

const observerSource = "../../../../runtime/demoapp-launch/text_input.m"

func observerText(t *testing.T) string {
	t.Helper()
	src, err := os.ReadFile(observerSource)
	if err != nil {
		t.Fatalf("read the observer's source: %v", err)
	}
	return string(src)
}

// claimProgram builds the claim region with a main that runs one of its functions: wanted BASE N DEADLINE NOW, keep BASE N,
// drop BASE N RAN, take PATH (prints what it read).
func claimProgram(t *testing.T) string {
	t.Helper()
	cc, err := exec.LookPath("cc")
	if err != nil {
		t.Skip("no C compiler on this host: the observer's claim region is not compiled (its source pins still run)")
	}
	region := regexp.MustCompile(`(?s)BEGIN claim_pure.*?\*/\n(.*?)/\* END claim_pure \*/`).FindStringSubmatch(observerText(t))
	if region == nil {
		t.Fatal("the claim_pure region is missing from text_input.m")
	}
	dir := t.TempDir()
	program := `#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
` + region[1] + `
int main(int argc, char **argv) {
    if (argc == 3 && !strcmp(argv[1], "take")) {
        char buf[64];
        ssize_t count = claim_take_text(argv[2], buf, sizeof(buf));
        if (count < 0) return 3;
        fputs(buf, stdout);
        return 0;
    }
    if (argc < 4) return 2;
    const char *op = argv[1], *base = argv[2];
    int n = atoi(argv[3]);
    if (!strcmp(op, "wanted") && argc == 6) { printf("%d\n", claim_wanted(base, n, atoll(argv[4]), atoll(argv[5]))); return 0; }
    if (!strcmp(op, "keep")) { printf("%d\n", claim_keep_result(base, n)); return 0; }
    if (!strcmp(op, "drop") && argc == 5) { claim_drop(base, n, atoi(argv[4])); return 0; }
    return 2;
}
`
	source := filepath.Join(dir, "claim.c")
	if err = os.WriteFile(source, []byte(program), 0o600); err != nil {
		t.Fatal(err)
	}
	binary := filepath.Join(dir, "claim")
	if out, err := exec.CommandContext(t.Context(), cc, "-O1", "-Wall", "-Werror", "-Wno-unused-function", "-o", binary, source).CombinedOutput(); err != nil { //nolint:gosec // the host's compiler on a test file
		t.Fatalf("compile the claim region: %v\n%s", err, out)
	}
	return binary
}

func runClaim(t *testing.T, program string, args ...string) string {
	t.Helper()
	out, err := exec.CommandContext(t.Context(), program, args...).CombinedOutput() //nolint:gosec // the program this test built
	if err != nil {
		t.Fatalf("claim %v: %v\n%s", args, err, out)
	}
	return strings.TrimSpace(string(out))
}

func TestObserverRunsAClipboardCommandOnlyWhileItsCallerWaits(t *testing.T) {
	t.Parallel()
	program := claimProgram(t)
	folder := t.TempDir()
	base := filepath.Join(folder, "frostline-text")
	file := func(kind string, n int, suffix string) string {
		return base + "-" + kind + "-" + strconv.Itoa(n) + suffix
	}
	touch := func(path, body string) {
		t.Helper()
		if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	there := func(path string) bool {
		_, err := os.Lstat(path)
		return err == nil
	}

	// wanted: claimed, and no later than its deadline
	touch(file("cmd", 1, ".taken"), "pasteboard-read\n2000")
	for _, c := range []struct{ deadline, now, want string }{
		{"2000", "1999", "1"}, {"2000", "2000", "1"}, {"2000", "2001", "0"}, {"0", "1", "0"},
	} {
		if got := runClaim(t, program, "wanted", base, "1", c.deadline, c.now); got != c.want {
			t.Errorf("deadline %s at %s: wanted %s, want %s", c.deadline, c.now, got, c.want)
		}
	}
	if got := runClaim(t, program, "wanted", base, "2", "2000", "1"); got != "0" {
		t.Errorf("a command whose claim the core removed is wanted: %s", got)
	}

	// dropped while still claimed: its caller hears it expired, with no text; the core removes the files
	for n, ran := range map[int]string{3: "false", 4: "true"} {
		touch(file("cmd", n, ".taken"), "pasteboard-write\n2000\n6\ns3cret")
		touch(file("cmd", n, ".started"), `{"queued_ms":1}`)
		flag := "0"
		if ran == "true" {
			flag = "1"
		}
		runClaim(t, program, "drop", base, strconv.Itoa(n), flag)
		body, err := os.ReadFile(file("result", n, ".json")) //nolint:gosec // a test folder
		want := `{"n":` + strconv.Itoa(n) + `,"status":"expired","ran":` + ran + "}\n"
		if err != nil || string(body) != want {
			t.Errorf("command %d dropped while claimed answered %q (%v), want %q", n, body, err, want)
		}
		if there(file("result", n, ".json.tmp")) {
			t.Errorf("command %d left its answer's staging file", n)
		}
	}

	// dropped once its claim is gone: nothing is written and its record goes
	touch(file("cmd", 5, ".started"), `{"queued_ms":1}`)
	runClaim(t, program, "drop", base, "5", "1")
	if there(file("result", 5, ".json")) || there(file("cmd", 5, ".started")) {
		t.Error("a command whose caller gave up was answered, or its record stayed")
	}

	// an answer renamed into place after the core removed the claim goes with it; a claimed one stays
	touch(file("result", 6, ".json"), `{"status":"ok","text":"s3cret"}`)
	if got := runClaim(t, program, "keep", base, "6"); got != "0" || there(file("result", 6, ".json")) {
		t.Errorf("an answer that outlived its claim stayed (keep %s)", got)
	}
	touch(file("cmd", 7, ".taken"), "pasteboard-read\n2000")
	touch(file("result", 7, ".json"), `{"status":"ok","text":"x"}`)
	if got := runClaim(t, program, "keep", base, "7"); got != "1" || !there(file("result", 7, ".json")) {
		t.Errorf("a claimed command's answer was removed (keep %s)", got)
	}

	// the claim loop's read empties the claim: the --set text does not stay in frames/ whatever becomes of the core
	touch(file("cmd", 8, ".taken"), "pasteboard-write\n2000\n6\ns3cret")
	if got := runClaim(t, program, "take", file("cmd", 8, ".taken")); got != "pasteboard-write\n2000\n6\ns3cret" {
		t.Errorf("the claim read %q", got)
	}
	if body, err := os.ReadFile(file("cmd", 8, ".taken")); err != nil || len(body) != 0 { //nolint:gosec // a test folder
		t.Errorf("the claim still holds %q (%v): it must stay, empty", body, err)
	}
	runClaim(t, program, "drop", base, "8", "1") // dropped while claimed after the read: nothing in frames/ holds the text
	if left, _ := filepath.Glob(filepath.Join(folder, "frostline-text-*-8*")); len(left) > 0 {
		for _, name := range left {
			if body, _ := os.ReadFile(name); strings.Contains(string(body), "s3cret") { //nolint:gosec // a test folder
				t.Errorf("%s holds the set text after an expired drop", filepath.Base(name))
			}
		}
	}
}

// The Objective-C around the region: the clipboard branch checks before and after it runs and writes its answer through the
// claim check, and the claim loop drops the command forget swaps in.
func TestObserverClipboardBranchUsesTheClaimChecks(t *testing.T) {
	t.Parallel()
	src := observerText(t)
	branch := regexp.MustCompile(`(?s)if \(\[verb isEqualToString:@"pasteboard-read"\] \|\| \[verb isEqualToString:@"pasteboard-write"\]\) \{(.*?)\n        \}`).FindStringSubmatch(src)
	if branch == nil {
		t.Fatal("the clipboard branch is missing from text_input.m")
	}
	steps := regexp.MustCompile(`drop_command\(n, verb, NO\)|pasteboard_write\(result, rest\)|drop_command\(n, verb, YES\)|write_claimed_result\(n, result\)|write_result\(n, result\)`).
		FindAllString(branch[1], -1)
	want := []string{"drop_command(n, verb, NO)", "pasteboard_write(result, rest)", "drop_command(n, verb, YES)", "write_claimed_result(n, result)"}
	if strings.Join(steps, " | ") != strings.Join(want, " | ") {
		t.Fatalf("the clipboard branch runs %q, want %q", steps, want)
	}
	if !strings.Contains(src, `if ([verb isEqualToString:@"`+ax.ExpiredVerb+`"]) { unlink(taken); continue; }`) {
		t.Fatal("the claim loop does not drop the command forget swaps in")
	}
	if !strings.Contains(src, `ssize_t count = claim_take_text(taken, buffer, sizeof(buffer));`) {
		t.Fatal("the claim loop does not read the command through claim_take_text (which empties the claim)")
	}
	// the wrapper the branch writes through: the answer first, then the check that takes it back if the claim went
	wrapper := regexp.MustCompile(`(?s)static void write_claimed_result\(int n, NSDictionary \*result\) \{\n(.*?)\n\}`).FindStringSubmatch(src)
	if len(wrapper) < 2 || !regexp.MustCompile(`(?s)^\s*write_result\(n, result\);.*claim_keep_result\(base, n\);\s*$`).MatchString(wrapper[1]) {
		t.Fatal("write_claimed_result does not write the answer and then run the claim's keep check")
	}
}
