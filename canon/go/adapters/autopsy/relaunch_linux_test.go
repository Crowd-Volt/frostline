package autopsy_test

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	domain "frostline/domain/autopsy"
	"frostline/ports"
)

// The launcher's lines of two real phones, 2026-12-22 and 12-21. One replaced its app alone, twice; the other started its services again too,
// and DisplayHost's image then ended with the app's own status. Neither app ended by itself, and the autopsy of both said that it crashed.
const (
	appReplacedAlone = `linux-display launched actual-child pid=1913695 mono_us=158678698505
linux-display real-child pid=1913695 waited=1913695 status=9 mono_us=158720328047
linux-display app-only cycle=1 archived=105 dir=/frames/app-only.1 mono_us=158720331734
linux-display app-only cycle=1 replaced child=1913695 generation=2 mono_us=158720331983
linux-display launched actual-child pid=1935767 mono_us=158720343209
linux-display app-only cycle=1 old=1913695 new=1935767 exit-code=137 replace_us=15069 mono_us=158720343257
linux-display real-child pid=1935767 waited=1935767 status=9 mono_us=158750258356
linux-display app-only cycle=2 archived=213 dir=/frames/app-only.2 mono_us=158750267652
linux-display app-only cycle=2 replaced child=1935767 generation=3 mono_us=158750276562
linux-display launched actual-child pid=1966252 mono_us=158750292631
linux-display app-only cycle=2 old=1935767 new=1966252 exit-code=137 replace_us=34165 mono_us=158750292656`
	servicesToo = `linux-display launched actual-child pid=3856843 mono_us=74430102445
linux-display real-child pid=3856843 waited=3856843 status=9 mono_us=74435007594
linux-display bootstrap-stage image pid=3856188 waited=3856188 status=8900 killed=0 mono_us=74435071905
linux-display launched actual-child pid=3857699 mono_us=74436510755`
	// a third, 2026-12-29: both stages of DisplayHost say that they pass the app's end on, the second time after somebody else's SIGKILL
	stagesSaySo = `linux-display launched actual-child pid=693285 mono_us=7941146807
linux-display real-child pid=693285 waited=693285 status=9 mono_us=7942478728
darling: exit-trace status=137 tid=693267 pc=0x237F73720 mono_us=7942486325
linux-display bootstrap-stage image pid=693267 waited=693267 status=8900 killed=0 mono_us=7942513490
darling: exit-trace status=137 tid=693261 pc=0x237F73720 mono_us=7942513563
linux-display launched actual-child pid=694623 mono_us=7950513237`
	killedAfterIt = `
linux-display real-child pid=694623 waited=694623 status=9 mono_us=7952806209
darling: exit-trace status=137 tid=694605 pc=0x237F73720 mono_us=7952819590
linux-display bootstrap-stage image pid=694605 waited=694605 status=8900 killed=0 mono_us=7952854940
darling: exit-trace status=137 tid=694600 pc=0x237F73720 mono_us=7952855042`
	startedAgain = `
linux-display launched actual-child pid=695342 mono_us=7958520326`
)

// row is a relaunch in the session's record: from which process, and when it saw that one gone and the request taken, in seconds.
func row(from, to, phases string) string {
	return fmt.Sprintf(`{"from_pid":%s,"pid":%s,"phases":{%s}}`, from, to, phases)
}

const inOrder = `"request_taken":0.02,"app_exit":0.04`

func ready(more string, rows ...string) string {
	return `{"id":"agent-last","run":"RUN","state":"ready","ui":true` + more + `,"relaunches":[` + strings.Join(rows, ",") + `]}`
}

func TestARelaunchIsNoCrash(t *testing.T) {
	var often, last20, older []string
	often = append(often, "linux-display launched actual-child pid=1000")
	for pid := 1000; pid < 1030; pid++ {
		often = append(often, fmt.Sprintf("linux-display real-child pid=%d waited=%d status=9", pid, pid),
			fmt.Sprintf("linux-display launched actual-child pid=%d", pid+1))
		if pid < 1010 {
			older = append(older, fmt.Sprint(pid))
		} else {
			last20 = append(last20, row(fmt.Sprint(pid), fmt.Sprint(pid+1), inOrder))
		}
	}
	for _, tc := range []struct{ name, log, session, says, ends string }{
		{"the app alone, twice", appReplacedAlone, ready("", row("1913695", "1935767", inOrder), row("1935767", "1966252", inOrder)),
			"The app was relaunched 2 times.", "relaunch+relaunched,relaunch+relaunched,no-end"},
		{"the services too", servicesToo, ready("", row("3856843", "3857699", inOrder)), "The app was relaunched once.", "relaunch+relaunched,no-end"},
		{"the services too, and both stages say so", stagesSaySo, ready("", row("693285", "694623", inOrder)), "The app was relaunched once.", "relaunch+relaunched,no-end"},
		{"a relaunch whose command was stopped", servicesToo, ready("", `{"from_pid":3856843,"pid":3857699,"cut_short":true}`),
			"The app was relaunched once.", "relaunch+relaunched,no-end"},
		{"more often than the record holds rows", strings.Join(often, "\n"), ready(`,"relaunched_pids":[`+strings.Join(older, ",")+`]`, last20...),
			"The app was relaunched 30 times.", strings.Repeat("relaunch+relaunched,", 30) + "no-end"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			res := readLast(t, strings.Split(tc.log, "\n"), tc.session)
			v := res.Obj("verdict")
			if v.Str("kind") != "ok" || !strings.HasSuffix(v.Str("summary"), tc.says) || strings.Contains(v.Str("summary"), "SIGKILL") {
				t.Errorf("the verdict is %s", domain.Marshal(v))
			}
			if got := strings.Join(ends(res), ","); got != tc.ends {
				t.Errorf("process ends %s", got)
			}
		})
	}
}

func TestACrashBesideARelaunchIsTold(t *testing.T) {
	killed := func(log string) string { return strings.Replace(log, "status=9", "status=8b", 1) }
	first := row("3856843", "3857699", inOrder)
	ours := row("693285", "694623", inOrder)
	for _, tc := range []struct{ name, log, session, signal, says string }{
		{"it crashed, and was started again", killed(servicesToo), ready("", row("null", "3857699", inOrder)), "SIGSEGV", "started again after that (pid 3857699)"},
		{"it crashed while a relaunch began", killed(servicesToo), ready("", first), "SIGSEGV", "started again after that (pid 3857699)"},
		{"it crashed after a relaunch", servicesToo + "\nlinux-display real-child pid=3857699 waited=3857699 status=8b", ready("", first), "SIGSEGV", "exited with SIGSEGV"},
		{"something else killed it, and it was started again", servicesToo, ready("", row("null", "3857699", inOrder)), "SIGKILL", "exited with SIGKILL"},
		{"something else killed it after a relaunch", servicesToo + "\nlinux-display real-child pid=3857699 waited=3857699 status=9", ready("", first), "SIGKILL", "exited with SIGKILL"},
		{"both stages say so, but no relaunch sent it", stagesSaySo, ready("", row("null", "694623", inOrder)), "SIGKILL", "exited with SIGKILL"},
		{"both stages say so of the one after a relaunch", stagesSaySo + killedAfterIt, ready("", ours), "SIGKILL", "exited with SIGKILL"},
		{"and it was started again", stagesSaySo + killedAfterIt + startedAgain, ready("", ours, row("null", "695342", inOrder)), "SIGKILL",
			"started again after that (pid 695342)"},
		{"a stage ended by another signal than its app", strings.Replace(stagesSaySo, "status=137 tid=693261", "status=139 tid=693261", 1), ready("", ours),
			"SIGSEGV", "exited with SIGSEGV"},
		{"it wrote of a SIGKILL while it ran", strings.Replace(stagesSaySo, "\nlinux-display real-child", "\ndarling: exit-trace status=137 tid=1 pc=0x1\nlinux-display real-child", 1),
			ready("", ours), "SIGKILL", "exited with SIGKILL"},
		{"it crashed, something else killed it, and it was started again", killed(servicesToo) + "\nlinux-display real-child pid=3857699 waited=3857699 status=9\n" +
			"linux-display launched actual-child pid=3857700", ready("", row("null", "3857699", inOrder), row("null", "3857700", inOrder)),
			"SIGKILL", "earlier end in this session: pid 3856843 with SIGSEGV"},
		{"it was gone before the request was taken", servicesToo, ready("", row("3856843", "3857699", `"app_exit":0.0,"request_taken":0.05`)), "SIGKILL", "exited with SIGKILL"},
		{"the supervisor saw it killed when no relaunch had begun", servicesToo, ready(`,"app_exit":{"pid":3856843,"exit_signal":"SIGKILL","verified":true}`, first),
			"SIGKILL", "exited with SIGKILL"},
		{"the app wrote that a relaunch ended it", servicesToo + "\nlinux-display real-child pid=3857699 waited=3857699 status=9\n" +
			"linux-display app-only cycle=1 old=3857699 new=3857700 exit-code=137 replace_us=1\nlinux-display launched actual-child pid=3857700", ready("", first),
			"SIGKILL", "exited with SIGKILL"},
		{"the app wrote a relaunch's receipt and crashed", strings.Replace(servicesToo, "\nlinux-display bootstrap",
			"\nlinux-display real-child pid=3856843 waited=3856843 status=8b\nlinux-display bootstrap", 1), ready("", first), "", "exited with"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			v := readLast(t, strings.Split(tc.log, "\n"), tc.session).Obj("verdict")
			if v.Str("kind") != "crash" || tc.signal != "" && v.Obj("signal").Str("name") != tc.signal || !strings.Contains(v.Str("summary"), tc.says) {
				t.Errorf("the verdict is %s", domain.Marshal(v))
			}
		})
	}
}

func TestARelaunchThatBroughtNoAppUpIsNoCrash(t *testing.T) {
	log := strings.Split(servicesToo, "\n")[:3]
	v := readLast(t, log, strings.Replace(ready(`,"relaunched_pids":[3856843]`), `"ready"`, `"relaunching"`, 1)).Obj("verdict")
	if v.Str("kind") == "crash" || strings.Contains(v.Str("summary"), "SIGKILL") {
		t.Errorf("the verdict is %s", domain.Marshal(v))
	}
}

func TestAKillAtTheMemoryLimitIsToldAfterARelaunch(t *testing.T) {
	state := t.TempDir()
	run, controller := filepath.Join(state, "runs", "agent-last"), filepath.Join(state, "controller-runs", "app-h85-I-20261121T120000Z-00cafe")
	for name, text := range map[string]string{
		filepath.Join(run, "stderr.log"):              stagesSaySo + killedAfterIt + startedAgain + "\n",
		filepath.Join(run, "run", "launch.stdout"):    `{"controller":"` + controller + `","installed":true}` + "\n",
		filepath.Join(controller, "unit-cgroup.json"): `{"cgroup":{"unit":"u","files":{"memory.events":"oom 1\noom_kill 1\n"}}}`,
	} {
		if err := os.MkdirAll(filepath.Dir(name), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(name, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	session := strings.Replace(ready(`,"unit":"ios-linux-app-h85-I-20261121T120000Z-00cafe.service"`, row("693285", "694623", inOrder), row("null", "695342", inOrder)), "RUN", run, 1)
	v := analyze(t, &ports.AutopsyRequest{RunDir: run, State: state, Runs: filepath.Join(state, "runs"), Saved: []byte(session)}).Obj("verdict")
	if v.Str("kind") != "oom" || v.Obj("signal").Str("name") != "SIGKILL" {
		t.Errorf("the verdict is %s", domain.Marshal(v))
	}
}
