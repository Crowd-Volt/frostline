package autopsy_test

import (
	"fmt"
	"strings"
	"testing"

	domain "frostline/domain/autopsy"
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
	for _, tc := range []struct{ name, log, session, signal, says string }{
		{"it crashed, and was started again", killed(servicesToo), ready("", row("null", "3857699", inOrder)), "SIGSEGV", "started again after that (pid 3857699)"},
		{"it crashed while a relaunch began", killed(servicesToo), ready("", first), "SIGSEGV", "started again after that (pid 3857699)"},
		{"it crashed after a relaunch", servicesToo + "\nlinux-display real-child pid=3857699 waited=3857699 status=8b", ready("", first), "SIGSEGV", "exited with SIGSEGV"},
		{"something else killed it, and it was started again", servicesToo, ready("", row("null", "3857699", inOrder)), "SIGKILL", "exited with SIGKILL"},
		{"something else killed it after a relaunch", servicesToo + "\nlinux-display real-child pid=3857699 waited=3857699 status=9", ready("", first), "SIGKILL", "exited with SIGKILL"},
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
