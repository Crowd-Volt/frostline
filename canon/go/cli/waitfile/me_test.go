package waitfile

import (
	"os/user"
	"testing"
)

// A refusal names the account that may not read the path by its name.
func TestMeIsTheAccountsName(t *testing.T) {
	u, err := user.Current()
	if err != nil {
		t.Fatal(err)
	}
	if got := me(); got != u.Username {
		t.Fatalf("me() = %q, want %q", got, u.Username)
	}
}
