package workspace

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"

	"frostline/adapters/workspace/workspacetest"
	"frostline/internal/procfacts"
)

// hiddenBox is a /proc with hidepid=invisible and a group the core is not in, inside a launcher namespace, whose device unit lists
// one live process that the fixture's /proc does not show (a real child, so its pidfd pins it) and, when gone is set, one ended.
type hiddenBox struct {
	answer    func(tid int32) (procfacts.Facts, bool, error)
	proc      string
	vouchRoot string
	asked     []int32
	hiddenPID int
	gonePID   int
}

const (
	hiddenTarget    = "/var/lib/frostline/core-io"
	hiddenRealState = "/home/u/.local/state/frostline"
	hiddenHost      = "24 1 0:19 / / rw - overlay overlay rw\n25 24 8:1 /home/u/.local/state/frostline /var/lib/frostline rw - ext4 /dev/root rw\n"
	hiddenMasked    = hiddenHost + "30 25 0:20 / " + hiddenTarget + " ro,nosuid,nodev,noexec - tmpfs frostline-nsguard ro\n" +
		"31 24 0:21 / " + hiddenRealState + "/core-io ro,nosuid,nodev,noexec - tmpfs frostline-nsguard ro\n"
)

func liveChild(t *testing.T) int {
	t.Helper()
	cmd := exec.CommandContext(t.Context(), "sleep", "60")
	must(t, cmd.Start())
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	return cmd.Process.Pid
}

func endedChild(t *testing.T) int {
	t.Helper()
	cmd := exec.CommandContext(t.Context(), "true")
	must(t, cmd.Run())
	return cmd.Process.Pid
}

func newHiddenBox(t *testing.T, gone bool) *hiddenBox {
	t.Helper()
	b := &hiddenBox{proc: workspacetest.HostProc(t), vouchRoot: t.TempDir(), hiddenPID: liveChild(t)}
	pids := []int{b.hiddenPID}
	if gone {
		b.gonePID = endedChild(t)
		pids = append(pids, b.gonePID)
	}
	unit := "0::/user.slice/user-" + strconv.Itoa(os.Geteuid()) + ".slice/user@" + strconv.Itoa(os.Geteuid()) + ".service/app.slice/ios-linux-app-x.service\n"
	for _, pid := range pids {
		thread := filepath.Join(b.proc, strconv.Itoa(pid), "task", strconv.Itoa(pid))
		must(t, os.MkdirAll(thread, 0o700))
		must(t, os.WriteFile(filepath.Join(thread, "cgroup"), []byte(unit), 0o600))
	}
	workspacetest.Cgroups(t, b.proc)
	for _, pid := range pids { // /proc shows neither: one is hidden, the other gone
		must(t, os.RemoveAll(filepath.Join(b.proc, strconv.Itoa(pid))))
	}
	mounts := hiddenHost + mountIDOf(t, b.proc) + " 24 0:64 / " + b.proc + " rw,nosuid - proc proc rw,hidepid=invisible,gid=" + strconv.Itoa(unusedGroup(t)) + "\n"
	must(t, os.WriteFile(filepath.Join(b.proc, "self", "mountinfo"), []byte(mounts), 0o600))
	must(t, os.WriteFile(filepath.Join(b.proc, "self", "gid_map"), []byte("         0          0 4294967295\n"), 0o600))
	must(t, os.MkdirAll(filepath.Join(b.vouchRoot, strconv.Itoa(os.Getuid())), 0o700))
	return b
}

func (b *hiddenBox) reader(tid int32, ino uint64) (procfacts.Facts, bool, error) {
	b.asked = append(b.asked, tid)
	if want, _, err := taskAlive(int(tid)); err != nil || want != ino {
		return procfacts.Facts{}, false, errors.New("asked by another inode than the thread's own")
	}
	return b.answer(tid)
}

func (b *hiddenBox) check(t *testing.T, reader HiddenThreads) error {
	t.Helper()
	standInPaths.Store(&[2]string{b.vouchRoot, b.proc})
	return CheckNamespaces(b.proc, hiddenTarget, os.Geteuid(), reader)
}

func hiddenView(mounts string) procfacts.Facts {
	return procfacts.Facts{Cgroup: "/user.slice/user-1.slice/user@1.service/app.slice/ios-linux-app-x.service",
		State: "S", Start: "4242", Mountinfo: mounts, Tgid: 77}
}

func TestADeviceThreadHidepidHidesIsReadThroughTheService(t *testing.T) { //nolint:paralleltest // points package variables at a fixture
	if _, alive, err := taskAlive(os.Getpid()); err != nil || !alive {
		t.Skipf("no thread pidfds on this kernel (Linux 6.9): %v", err)
	}
	record := filepath.Join(t.TempDir(), "userns.json")
	must(t, os.WriteFile(record, []byte(`{"real_state": "`+hiddenRealState+`"}`), 0o600))
	old := userNamespaceRecord
	userNamespaceRecord = record
	t.Cleanup(func() { userNamespaceRecord = old; standInPaths.Store(nil) })
	unmasked := hiddenView(hiddenHost)
	for _, tc := range []struct {
		answer  func(b *hiddenBox) (procfacts.Facts, bool, error)
		name    string
		vouch   string
		allow   bool
		repeats bool // a refusal checkSettled repeats (the thread's own view), not a read failure
	}{
		{name: "masked at both paths", answer: func(*hiddenBox) (procfacts.Facts, bool, error) { return hiddenView(hiddenMasked), true, nil }, allow: true},
		{name: "unmasked", answer: func(*hiddenBox) (procfacts.Facts, bool, error) { return unmasked, true, nil }, repeats: true},
		{name: "only the in-namespace path masked", answer: func(*hiddenBox) (procfacts.Facts, bool, error) {
			return hiddenView(hiddenHost + "30 25 0:20 / " + hiddenTarget + " ro,nosuid,nodev,noexec - tmpfs frostline-nsguard ro\n"), true, nil
		}, repeats: true},
		{name: "no task of the account by that inode", answer: func(*hiddenBox) (procfacts.Facts, bool, error) { return procfacts.Facts{}, false, nil }, allow: true},
		{name: "the service cannot answer", answer: func(*hiddenBox) (procfacts.Facts, bool, error) {
			return procfacts.Facts{}, false, errors.New("facts connection lost twice")
		}},
		{name: "a zombie", answer: func(*hiddenBox) (procfacts.Facts, bool, error) {
			z := unmasked
			z.State = "Z"
			return z, true, nil
		}, allow: true},
		{name: "no longer in a device unit", answer: func(*hiddenBox) (procfacts.Facts, bool, error) {
			out := unmasked
			out.Cgroup = "/user.slice/user-1.slice/session-3.scope"
			return out, true, nil
		}, allow: true},
		{name: "a stand-in the service vouches for", vouch: "4242", answer: func(*hiddenBox) (procfacts.Facts, bool, error) { return unmasked, true, nil }, allow: true},
		{name: "a vouch for another start", vouch: "4241", answer: func(*hiddenBox) (procfacts.Facts, bool, error) { return unmasked, true, nil }, repeats: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			b := newHiddenBox(t, true)
			b.answer = func(int32) (procfacts.Facts, bool, error) { return tc.answer(b) }
			if tc.vouch != "" {
				must(t, os.WriteFile(filepath.Join(b.vouchRoot, strconv.Itoa(os.Getuid()), "77"), []byte(tc.vouch+"\n"), 0o600))
			}
			err := b.check(t, b.reader)
			if (tc.allow && err != nil) || (!tc.allow && !errors.Is(err, errUnmaskedCoreIO)) {
				t.Fatalf("allow=%t, got %v", tc.allow, err)
			}
			var refused processRefused
			if !tc.allow && errors.As(err, &refused) != tc.repeats {
				t.Fatalf("repeated=%t, want %t: %v", errors.As(err, &refused), tc.repeats, err)
			}
			if tc.repeats && !strings.Contains(err.Error(), "thread "+strconv.Itoa(b.hiddenPID)+":") {
				t.Fatalf("the refusal does not name the hidden thread: %v", err)
			}
			if len(b.asked) != 1 || b.asked[0] != int32(b.hiddenPID) { //nolint:gosec // a test pid
				t.Fatalf("asked %v, want only the live hidden thread %d (not the ended %d)", b.asked, b.hiddenPID, b.gonePID)
			}
		})
	}
	t.Run("no reader refuses at once", func(t *testing.T) {
		b := newHiddenBox(t, false)
		err := b.check(t, nil)
		var refused processRefused
		if !errors.Is(err, errUnmaskedCoreIO) || errors.As(err, &refused) || !strings.Contains(err.Error(), "gid= group") {
			t.Fatalf("got %v", err)
		}
	})
	t.Run("outside a launcher namespace a hidden thread refuses", func(t *testing.T) {
		userNamespaceRecord = filepath.Join(t.TempDir(), "absent.json")
		t.Cleanup(func() { userNamespaceRecord = record })
		b := newHiddenBox(t, false)
		b.answer = func(int32) (procfacts.Facts, bool, error) { return hiddenView(hiddenMasked), true, nil }
		if err := b.check(t, b.reader); !errors.Is(err, errUnmaskedCoreIO) || !strings.Contains(err.Error(), "outside a launcher namespace") {
			t.Fatalf("got %v", err)
		}
	})
}

// A hidden thread only another account's own cgroups list is not asked about: it holds no process of the core's account.
func TestAHiddenThreadOfAnotherAccountsCgroupIsNotAsked(t *testing.T) {
	t.Parallel()
	live := liveChild(t)
	probe := taskAlive
	processes, hidden, err := processesOf(t.TempDir(), []int{live}, []int{live}, probe, map[int]bool{live: true})
	if err != nil || len(processes) != 0 || len(hidden) != 0 {
		t.Fatalf("another account's thread: %v %v %v", processes, hidden, err)
	}
	processes, hidden, err = processesOf(t.TempDir(), []int{live}, []int{live}, probe, map[int]bool{})
	if err != nil || len(processes) != 0 || len(hidden) != 1 || hidden[0].tid != live {
		t.Fatalf("the account's own hidden thread: %v %v %v", processes, hidden, err)
	}
	processes, hidden, err = processesOf(t.TempDir(), []int{live}, []int{live}, nil, map[int]bool{})
	if err != nil || len(processes) != 0 || len(hidden) != 0 {
		t.Fatalf("a /proc that shows everything: gone is gone: %v %v %v", processes, hidden, err)
	}
}
