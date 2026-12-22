package guest

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strconv"
	"testing"
	"time"
)

func openTemp(t *testing.T) (*Directory, string) {
	t.Helper()
	root := t.TempDir()
	if err := os.Mkdir(filepath.Join(root, "frames"), 0o700); err != nil {
		t.Fatal(err)
	}
	anchor, err := os.Open(root) //nolint:gosec // a test folder
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = anchor.Close() })
	dir, err := Open(context.Background(), anchor, "frames", uint32(os.Getuid())) //nolint:gosec // a uid
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = dir.Close() })
	return dir, filepath.Join(root, "frames")
}

func TestPublishWritesWholeAndRefusesATakenName(t *testing.T) {
	dir, folder := openTemp(t)
	ctx := context.Background()
	if err := dir.Publish(ctx, "frostline-text-cmd-1.txt", []byte("tree\n")); err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(filepath.Join(folder, "frostline-text-cmd-1.txt")); string(got) != "tree\n" { //nolint:gosec // a test folder
		t.Fatalf("published %q", got)
	}
	if err := dir.Publish(ctx, "frostline-text-cmd-1.txt", []byte("x")); !errors.Is(err, ErrExists) {
		t.Fatalf("a taken name must be refused, got %v", err)
	}
	// a name the guest turned into a link is taken too, and the link's target is never written
	target := filepath.Join(t.TempDir(), "outside")
	if err := os.Symlink(target, filepath.Join(folder, "frostline-text-cmd-2.txt")); err != nil {
		t.Fatal(err)
	}
	if err := dir.Publish(ctx, "frostline-text-cmd-2.txt", []byte("x")); !errors.Is(err, ErrExists) {
		t.Fatalf("a link in the name's place must be refused, got %v", err)
	}
	if _, err := os.Stat(target); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("publish wrote through a link")
	}
	if entries, _ := os.ReadDir(folder); len(entries) != 2 {
		t.Fatalf("a refused publish left its staging file: %v", entries)
	}
	for _, bad := range []string{"../x", "a/b", ""} {
		if err := dir.Publish(ctx, bad, nil); !errors.Is(err, ErrEscape) {
			t.Errorf("name %q: %v", bad, err)
		}
	}
}

func TestSwapReplacesOnlyANameThatIsThere(t *testing.T) {
	dir, folder := openTemp(t)
	ctx := context.Background()
	name := filepath.Join(folder, "frostline-text-cmd-1.txt")
	if swapped, err := dir.Swap(ctx, "frostline-text-cmd-1.txt", []byte("expired\n")); swapped || err != nil {
		t.Fatalf("a missing name: swapped %v, %v", swapped, err)
	}
	if entries, _ := os.ReadDir(folder); len(entries) != 0 {
		t.Fatalf("a swap of a missing name made it or left its staging file: %v", entries)
	}
	if err := os.WriteFile(name, []byte("pasteboard-write\ns3cret"), 0o600); err != nil {
		t.Fatal(err)
	}
	if swapped, err := dir.Swap(ctx, "frostline-text-cmd-1.txt", []byte("expired\n")); !swapped || err != nil {
		t.Fatalf("a name that is there: swapped %v, %v", swapped, err)
	}
	if got, _ := os.ReadFile(name); string(got) != "expired\n" { //nolint:gosec // a test folder
		t.Fatalf("swapped in %q", got)
	}
	if entries, _ := os.ReadDir(folder); len(entries) != 1 {
		t.Fatalf("the replaced file (its text) stayed: %v", entries)
	}
	// a link in the name's place is replaced, never written through
	target := filepath.Join(t.TempDir(), "outside")
	if err := os.Symlink(target, filepath.Join(folder, "frostline-text-cmd-2.txt")); err != nil {
		t.Fatal(err)
	}
	if swapped, err := dir.Swap(ctx, "frostline-text-cmd-2.txt", []byte("x")); !swapped || err != nil {
		t.Fatalf("a link: swapped %v, %v", swapped, err)
	}
	if _, err := os.Stat(target); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("swap wrote through a link")
	}
	if _, err := dir.Swap(ctx, "../x", nil); !errors.Is(err, ErrEscape) {
		t.Fatalf("an escaping name: %v", err)
	}
}

func TestExistsSeesLinksAndNeverFollowsThem(t *testing.T) {
	dir, folder := openTemp(t)
	ctx := context.Background()
	if ok, err := dir.Exists(ctx, "a"); ok || err != nil {
		t.Fatalf("missing: %v %v", ok, err)
	}
	if err := os.Symlink("/nonexistent", filepath.Join(folder, "a")); err != nil {
		t.Fatal(err)
	}
	if ok, err := dir.Exists(ctx, "a"); !ok || err != nil {
		t.Fatalf("a dangling link is a taken name: %v %v", ok, err)
	}
}

func TestListMatchingFindsNamesInAFolderOfManyOthers(t *testing.T) {
	dir, folder := openTemp(t)
	for i := range 3000 {
		if err := os.WriteFile(filepath.Join(folder, "frostline-text-result-"+strconv.Itoa(i)+".json"), nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	for _, name := range []string{"frostline-hosted-12.ready", "frostline-hosted-9.ready", "frostline-hosted-9-text-cmd-1.txt"} {
		if err := os.WriteFile(filepath.Join(folder, name), nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	got, err := dir.ListMatching(context.Background(), "frostline-hosted-", ".ready", 8)
	if err != nil || len(got) != 2 {
		t.Fatalf("got %v, %v", got, err)
	}
	if _, err := dir.ListMatching(context.Background(), "frostline-hosted-", ".ready", 1); !errors.Is(err, ErrTooLarge) {
		t.Fatalf("more matches than the bound must be refused, got %v", err)
	}
}

func TestWatchWakesOnANewFileAndEndsWithItsContext(t *testing.T) {
	dir, folder := openTemp(t)
	watch, err := dir.Watch()
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = watch.Close() }()
	go func() {
		time.Sleep(20 * time.Millisecond)
		_ = os.WriteFile(filepath.Join(folder, "r.json"), []byte("{}"), 0o600)
	}()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := watch.Wait(ctx); err != nil {
		t.Fatalf("a created file must wake the watch: %v", err)
	}
	// the create and the close of one write are two events: drain them, then the folder is quiet and the wait ends with its context
	var err2 error
	for range 5 {
		short, stop := context.WithTimeout(context.Background(), 50*time.Millisecond)
		err2 = watch.Wait(short)
		stop()
		if err2 != nil {
			break
		}
	}
	if !errors.Is(err2, context.DeadlineExceeded) {
		t.Fatalf("a quiet folder must end with the context, got %v", err2)
	}
}

// A command of exactly the bound is published and swapped in; one byte more is neither.
func TestTheBoundOfAPublishedFileIsItsLastAcceptedSize(t *testing.T) {
	dir, folder := openTemp(t)
	ctx := t.Context()
	most := make([]byte, MaxPublishBytes)
	for i := range most {
		most[i] = 'a'
	}
	const name = "frostline-text-cmd-1.txt"
	if err := dir.Publish(ctx, name, append(most, 'a')); !errors.Is(err, ErrEscape) {
		t.Fatalf("publish of one byte too many: %v", err)
	}
	if err := dir.Publish(ctx, name, most); err != nil {
		t.Fatalf("publish of the bound: %v", err)
	}
	if swapped, err := dir.Swap(ctx, name, append(most, 'a')); swapped || !errors.Is(err, ErrEscape) {
		t.Fatalf("swap of one byte too many: %v %v", swapped, err)
	}
	most[0] = 'b'
	if swapped, err := dir.Swap(ctx, name, most); !swapped || err != nil {
		t.Fatalf("swap of the bound: %v %v", swapped, err)
	}
	if got, err := os.ReadFile(filepath.Join(folder, name)); err != nil || len(got) != MaxPublishBytes || got[0] != 'b' { //nolint:gosec // a test folder
		t.Fatalf("%d bytes published, %v", len(got), err)
	}
}
