package session

import (
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"testing"
)

// bookFixture is an account with records in its base folder and a token's scope: a session whose record names d1 with a client,
// one whose connection named d1 and d2, a token's session whose run started s1, one that names s1 (the starter's alone), an
// unreadable record and lock files beside them. It returns the core's view, whose folder reads reads counts.
func bookFixture(t *testing.T) (core *Store, reads *int) {
	t.Helper()
	state := t.TempDir()
	open := func(scope string) *Store {
		t.Helper()
		store, err := Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state, ScopeEnv: scope}[key] })
		if err != nil {
			t.Fatal(err)
		}
		return store
	}
	account, token := open(""), open("tok-a")
	starts := []struct {
		store *Store
		id    ID
		named string
	}{{account, "sessa", ""}, {account, "sessb", "d1"}, {account, "sessc", ""}, {token, "sesst", ""}, {token, "sessu", "d2"}}
	for _, s := range starts {
		if _, err := s.store.Start(s.id, StartOptions{Kind: KindMCP, Keep: true, Named: s.named}); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := account.Update("sessa", func(r *Record) { r.Device, r.Client = "d1", &Client{Name: "Claude Code", Version: "2.1"} }); err != nil {
		t.Fatal(err)
	}
	if _, err := token.Update("sessu", func(r *Record) { r.Client = &Client{Name: "Other"} }); err != nil {
		t.Fatal(err)
	}
	core = open("").WithCurrent(func(string) (string, bool) { return "", false })
	if err := core.Claim("sesst", "s1", false); err != nil {
		t.Fatal(err)
	}
	if _, err := account.Update("sessc", func(r *Record) { r.Named = "s1" }); err != nil { // named after the claim, which it would refuse
		t.Fatal(err)
	}
	for _, name := range []string{"bad.json", ".sessz.lock", "sessz.keeper.lock", "gone.keeper.lock"} {
		if err := os.WriteFile(filepath.Join(state, "sessions", name), []byte("{"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	reads = new(int)
	core.readDir = func(dir string) ([]os.DirEntry, error) {
		*reads++
		return os.ReadDir(dir)
	}
	return core, reads
}

// bookDevices are the fixture's devices and rows more of no session (proof-N), as a listing asks of them.
func bookDevices(rows int) []string {
	devices := []string{"d1", "d2", "s1", "a-sessa", "a-sesst", "a-nobody", "a-", "plain", "", "solo", "@solo"}
	for i := range rows {
		devices = append(devices, fmt.Sprintf("proof-%04x", i))
	}
	return devices
}

// #3410: a Book answers who owns a device exactly as the store does (Owners, Holding of every session, Client), from one read of
// each record folder made at its first question, however many devices it is asked of; the store reads every folder per question.
func TestABookAnswersAsTheStoreFromOneReadOfEachFolder(t *testing.T) {
	core, reads := bookFixture(t)
	ids := []ID{"sessa", "sessb", "sessc", "sesst", "sessu", "nobody", "", "bad"}
	for _, rows := range []int{10, 400} {
		devices := bookDevices(rows)
		book := core.Book()
		*reads = 0
		for _, device := range devices {
			if got, want := book.Owners(device), core.Owners(device); !slices.Equal(got, want) {
				t.Errorf("Owners(%q): book %v, store %v", device, got, want)
			}
			if got, want := fmt.Sprintf("%+v", book.Client(device)), fmt.Sprintf("%+v", core.Client(device)); got != want {
				t.Errorf("Client(%q): book %+v, store %+v", device, got, want)
			}
			for _, id := range ids {
				gotRole, gotEnds := book.Holding(id, device)
				if role, ends := core.Holding(id, device); gotRole != role || gotEnds != ends {
					t.Errorf("Holding(%q, %q): book %q %q, store %q %q", id, device, gotRole, gotEnds, role, ends)
				}
			}
		}
		storeReads := *reads
		*reads = 0
		book = core.Book()
		if *reads != 0 {
			t.Fatalf("a book read %d folders before its first question", *reads)
		}
		for _, device := range devices {
			book.Owners(device)
			book.Client(device)
			for _, id := range ids {
				book.Holding(id, device)
			}
		}
		// one read of the scopes folder and one of each record folder (the base and tok-a), whatever the rows
		if *reads != 3 {
			t.Errorf("%d rows: the book read folders %d times, want 3 (the store read them %d times)", len(devices), *reads, storeReads)
		}
		if storeReads < len(devices) {
			t.Errorf("%d rows: the store read folders only %d times: the comparison counts nothing", len(devices), storeReads)
		}
	}
	// the fixture's answers themselves, so an equal wrong answer fails too
	book := core.Book()
	for device, want := range map[string][]ID{"d1": {"sessa", "sessb"}, "d2": {"sessu"}, "s1": {"sesst"}, "a-sessa": {"sessa"}, "plain": nil, "": nil} {
		if got := book.Owners(device); !slices.Equal(got, want) {
			t.Errorf("Owners(%q) = %v, want %v", device, got, want)
		}
	}
	if role, ends := book.Holding("sesst", "s1"); role != "started" || ends != EndsSession {
		t.Errorf("Holding(sesst, s1) = %q %q", role, ends)
	}
	if role, _ := book.Holding("sessc", "s1"); role != "session" {
		t.Errorf("Holding(sessc, s1) = %q: its record names s1", role)
	}
	if c := book.Client("d1"); c == nil || c.Name != "Claude Code" {
		t.Errorf("Client(d1) = %+v", c)
	}
	if c := book.Client("d2"); c == nil || c.Name != "Other" {
		t.Errorf("Client(d2) = %+v: a token scope's record", c)
	}
}

// A book of no store knows the a-IDs alone and answers unreadableID for every other device, as Store.owners of a nil store
// 
func TestABookOfNoStoreKnowsOnlyTheAIDs(t *testing.T) {
	book := (*Store)(nil).Book()
	if got := book.Owners("a-sessa"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("Owners(a-sessa) = %v", got)
	}
	if got := book.Owners("plain"); !slices.Equal(got, []ID{unreadableID}) {
		t.Errorf("Owners(plain) = %v, want the unreadableID owner", got)
	}
	if role, _ := book.Holding("sessa", "plain"); role != "" {
		t.Errorf("Holding(sessa, plain) = %q", role)
	}
	if book.Client("a-sessa") != nil {
		t.Error("a book of no store has a client")
	}
}
