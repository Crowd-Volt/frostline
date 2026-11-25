package service

import (
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestReconcileInstalledSessionLayout(t *testing.T) {
	state := t.TempDir()
	for _, tc := range []struct {
		name string
		path string
		want int
	}{
		{name: "named", path: "frostline-agent/devices/canary-core/session.json", want: 1},
		{name: "solo", path: "frostline-agent/session.json", want: 1},
		{name: "outside registry", path: "devices/canary-core/session.json", want: 0},
	} {
		t.Run(tc.name, func(t *testing.T) {
			path := filepath.Join(state, tc.path)
			if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
				t.Fatal(err)
			}
			body := fmt.Sprintf(`{"state":"ready","supervisor_pid":%d}`, os.Getpid())
			if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() {
				if err := os.Remove(path); err != nil {
					t.Error(err)
				}
			})
			if got, err := Reconcile(state, time.Second); err != nil || got != tc.want {
				t.Fatalf("Reconcile = %d, %v; want %d, nil", got, err, tc.want)
			}
		})
	}
}
