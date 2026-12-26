package observe

import "testing"

// An app that Frostline's own check of its files ended did not end by itself: the words and the way on are frostline_runs.app_ended's.
func TestAnAppThatTheOwnCheckEndedIsToldSo(t *testing.T) {
	t.Parallel()
	end := ReadAppEnd([]byte(`{"pid":70,"exit_signal":"SIGTERM","killed_by":"own-check","own_check":"a file differs"}`))
	want := "the app ended (SIGTERM): Frostline ended it: its own check of the files a phone starts from failed: a file differs"
	if got := end.Text("the app ended"); got != want || end.KilledBy != OwnCheck || end.Next.Said("").Next != "frostline doctor" {
		t.Errorf("%q, %+v", got, end)
	}
	if end = ReadAppEnd([]byte(`{"pid":70,"exit_signal":"SIGTERM"}`)); end.KilledBy != "" || end.Why != "" {
		t.Errorf("%+v", end)
	}
}
