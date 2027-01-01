package hostfacts

import (
	"os"
	"path/filepath"
	"testing"
	"time"
)

// A start's payload is in a folder of its own, STATE/secrets/SESSION/launch.json (frostline_core._private_launch_file): the stop of that
// session takes it and the folder, and nothing of another one's.
func TestAStopTakesTheSecretsOfItsOwnStart(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	s, _, _ := b.stopper()
	secrets := filepath.Join(b.state, "secrets")
	mine, others := filepath.Join(secrets, "s-1", "launch.json"), filepath.Join(secrets, "s-2", "launch.json")
	mustWrite(t, mine, "{}")
	mustWrite(t, others, "{}")
	b.record["secrets"] = map[string]any{"file": mine}
	s.dropSecrets(b.record)
	if _, err := os.Lstat(filepath.Dir(mine)); !os.IsNotExist(err) {
		t.Errorf("the stopped start's payload or its folder is still there: %v", err)
	}
	if _, err := os.Lstat(others); err != nil {
		t.Errorf("another start's payload went: %v", err)
	}
}

// An `up` that was killed may have left its payload before the record named it, and a phone that waited has a folder that no record names:
// both go by the session's own name, and a name that is none of a folder there leads nowhere.
func TestAStopTakesTheSecretsNoRecordNames(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	s, _, _ := b.stopper()
	secrets := filepath.Join(b.state, "secrets")
	payload, empty, others := filepath.Join(secrets, "s-1", "launch.json"), filepath.Join(secrets, "s-2"), filepath.Join(secrets, "s-3", "launch.json")
	mustWrite(t, payload, "{}")
	mustWrite(t, others, "{}")
	if err := os.Mkdir(empty, 0o700); err != nil {
		t.Fatal(err)
	}
	beside := filepath.Join(b.state, "launch.json")
	mustWrite(t, beside, "{}")
	delete(b.record, "secrets")
	for _, id := range []any{"s-1", "s-2", "", "..", ".", "../secrets/s-3", nil, 3} {
		b.record["id"] = id
		s.dropSecrets(b.record)
	}
	for _, gone := range []string{filepath.Dir(payload), empty} {
		if _, err := os.Lstat(gone); !os.IsNotExist(err) {
			t.Errorf("%s is still there: %v", gone, err)
		}
	}
	for _, kept := range []string{others, beside} {
		if _, err := os.Lstat(kept); err != nil {
			t.Errorf("%s went: %v", kept, err)
		}
	}
}

// A process of the phone gave the payload another name, or copied it: the folder goes with all that is in it, and nothing that a link in it
// names.
func TestAStopTakesEveryCopyInTheSecretsFolder(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	s, _, _ := b.stopper()
	secrets, outside := filepath.Join(b.state, "secrets"), t.TempDir()
	victim := filepath.Join(outside, "theirs", "launch.json")
	mustWrite(t, victim, "{}")
	own := filepath.Join(secrets, "s-1")
	mustWrite(t, filepath.Join(own, "renamed"), "{}")
	mustWrite(t, filepath.Join(own, "launch.json", "inside"), "{}")
	mustWrite(t, filepath.Join(own, "deep", "er", ".copy"), "{}")
	for name, to := range map[string]string{"folder": filepath.Dir(victim), "file": victim, "up": ".."} {
		if err := os.Symlink(to, filepath.Join(own, "deep", name)); err != nil {
			t.Fatal(err)
		}
	}
	others := filepath.Join(secrets, "s-2", "launch.json")
	mustWrite(t, others, "{}")
	b.record["id"] = "s-1"
	s.dropSecrets(b.record)
	if _, err := os.Lstat(own); !os.IsNotExist(err) {
		t.Errorf("the folder is still there: %v", err)
	}
	for _, kept := range []string{victim, others} {
		if _, err := os.Lstat(kept); err != nil {
			t.Errorf("%s went: %v", kept, err)
		}
	}
}

// Neither a link nor another name in a record leads the stop anywhere else, and another session's folder stays.
func TestAStopFollowsNothingToASecretsFile(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	s, _, _ := b.stopper()
	secrets, outside := filepath.Join(b.state, "secrets"), t.TempDir()
	victim := filepath.Join(outside, "launch.json")
	mustWrite(t, victim, "{}")
	if err := os.Symlink(outside, filepath.Join(secrets, "s-link")); err != nil {
		t.Fatal(err)
	}
	other := filepath.Join(secrets, "s-3", "notes.json")
	mustWrite(t, other, "{}")
	deep := filepath.Join(secrets, "s-3", "more", "launch.json")
	mustWrite(t, deep, "{}")
	for _, named := range []string{filepath.Join(secrets, "s-link", "launch.json"), other, deep, secrets + "/s-3/../s-link/launch.json",
		filepath.Join(secrets, ".s", "launch.json"), victim} {
		b.record["secrets"] = map[string]any{"file": named}
		s.dropSecrets(b.record)
	}
	for _, kept := range []string{victim, other, deep, filepath.Join(secrets, "s-link")} {
		if _, err := os.Lstat(kept); err != nil {
			t.Errorf("%s went: %v", kept, err)
		}
	}
}

// What a killed start left goes with any stop once it is old, whoever's it was; a young one may still be read.
func TestTheSweepTakesOldSecretsInTheirFolders(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	s, _, _ := b.stopper()
	secrets, outside := filepath.Join(b.state, "secrets"), t.TempDir()
	old, young := filepath.Join(secrets, "s-old", "launch.json"), filepath.Join(secrets, "s-young", "launch.json")
	victim := filepath.Join(outside, "launch.json")
	before := s.now().Add(-secretsMaxAge - time.Minute)
	for _, path := range []string{old, young, victim} {
		mustWrite(t, path, "{}")
	}
	for _, path := range []string{old, victim} {
		if err := os.Chtimes(path, before, before); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Symlink(outside, filepath.Join(secrets, "s-link")); err != nil {
		t.Fatal(err)
	}
	s.sweepSecrets()
	if _, err := os.Lstat(old); !os.IsNotExist(err) {
		t.Errorf("an old payload is still there: %v", err)
	}
	for _, kept := range []string{young, victim} {
		if _, err := os.Lstat(kept); err != nil {
			t.Errorf("%s went: %v", kept, err)
		}
	}
}
