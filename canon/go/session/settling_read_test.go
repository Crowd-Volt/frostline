package session

import (
	"path/filepath"
	"slices"
	"testing"
)

// closing is an open record whose close runs a step of the test: what happens between the read of the records and the answer.
type closing struct {
	recordFile
	then func()
}

func (c closing) Close() error {
	err := c.recordFile.Close()
	c.then()
	return err //nolint:wrapcheck // the test's own file
}

// settling is a new core that has not settled the claim of dev that sessa's launch in the ended core left: pass is the settle pass
// that binds it to that launch's run, of every device ("") or of dev alone.
func settling(t *testing.T, device string) (core *Store, pass func()) {
	t.Helper()
	ended, devices, _ := claimCore(t)
	started := &Started{Name: "dev", Ends: EndsSession}
	if err := ended.ClaimStarted("sessa", started); err != nil {
		t.Fatal(err)
	}
	devices.setDev("run-1", true)
	if device == "" {
		endedUnsettled.Store(true)
	} else {
		settledOn(device, false)
	}
	settle := restartedCore(ended)
	return restartedCore(ended), func() {
		written := func(string) (NewestRun, bool) { return NewestRun{ID: "run-1", Launch: started.Launch}, true }
		if bound, _, _, err := settle.SettleUnbound(device, false, written); err != nil || bound != 1 {
			t.Errorf("the settle pass: bound %d, %v", bound, err)
		}
	}
}

// Who has a device is read from the records and from the marks of the settle passes. A pass that ends between the two is seen
// whole: the records are read once more, by the store and by a book of it.
func TestAPassThatEndsDuringAReadIsSeenWhole(t *testing.T) {
	for _, device := range []string{"", "dev"} {
		for name, ask := range map[string]func(*Store) ([]ID, string){
			"the store": func(s *Store) ([]ID, string) { return s.Owners("dev"), "started" },
			"a book": func(s *Store) ([]ID, string) {
				b := s.Book()
				role, _ := b.Holding("sessa", "dev")
				return b.Owners("dev"), role
			},
			"a role": func(s *Store) ([]ID, string) { role, _ := s.Holding("sessa", "dev"); return s.Owners("dev"), role },
		} {
			t.Run(name+", a pass of "+map[string]string{"": "every device", "dev": "one"}[device], func(t *testing.T) {
				core, pass := settling(t, device)
				reads := 0
				core.openFile = func(path string) (recordFile, error) {
					file, err := openRecord(path)
					if err != nil || filepath.Base(path) != "sessa.json" {
						return file, err
					}
					reads++
					if reads > 1 {
						return file, nil
					}
					return closing{file, pass}, nil
				}
				if got, role := ask(core); !slices.Equal(got, []ID{"sessa"}) || role != "started" {
					t.Errorf("a pass ended while the records were read: Owners(dev) = %v, role %q, want [sessa] and started", got, role)
				}
				if reads != 2 {
					t.Errorf("the records were read %d times, want 2", reads)
				}
			})
		}
	}
}

// A book answers from its one read, with the marks of that moment: a pass that ends later changes neither.
func TestABookKeepsTheMarksOfItsRead(t *testing.T) {
	for _, device := range []string{"", "dev"} {
		core, pass := settling(t, device)
		book := core.Book()
		before := book.Owners("dev")
		role, _ := book.Holding("sessa", "dev")
		pass()
		after := book.Owners("dev")
		if again, _ := book.Holding("sessa", "dev"); !slices.Equal(before, after) || again != role {
			t.Errorf("one book before and after a pass: Owners(dev) %v and %v, the role %q and %q", before, after, role, again)
		}
		if got := core.Book().Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
			t.Errorf("a new book after the pass: Owners(dev) = %v, want [sessa]", got)
		}
	}
}
