package local

import (
	"reflect"
	"testing"
)

func TestWithoutSudoDropsTheSudoCallersIdentity(t *testing.T) {
	got := withoutSudo([]string{"HOME=/h", "SUDO_UID=0", "SUDO_USER=root", "SUDO_GID=0", "SUDO_COMMAND=x", "PATH=/usr/bin", "NOSUDO_X=1"})
	want := []string{"HOME=/h", "PATH=/usr/bin", "NOSUDO_X=1"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("got %v, want %v", got, want)
	}
}
