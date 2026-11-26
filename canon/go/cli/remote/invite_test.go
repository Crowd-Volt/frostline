package remote

import (
	"strings"
	"testing"
)

func TestInviteRoundTrip(t *testing.T) {
	pin := strings.Repeat("ab", 32)
	code := "AAAAAAAAAAAAAAAAAAAAAA"
	for host, url := range map[string]string{"box.example": "https://box.example:7401", "192.0.2.7": "https://192.0.2.7:7401", "fd7a::1": "https://[fd7a::1]:7401"} {
		inv, err := ParseInvite("flinv1:" + host + ":7401:" + pin + ":" + code)
		if err != nil || inv.Host != host || inv.Port != 7401 || inv.Code != code || inv.URL() != url {
			t.Fatalf("%s: %+v %v", host, inv, err)
		}
		if again, err := ParseInvite(inv.String()); err != nil || again != inv {
			t.Fatalf("round trip %s: %+v %v", host, again, err)
		}
		if _, err := ParseInvite(" " + inv.String() + "\n"); err != nil {
			t.Fatalf("surrounding space: %v", err)
		}
	}
}

func TestInviteRefusesDamagedOnes(t *testing.T) {
	pin, code := strings.Repeat("ab", 32), "AAAAAAAAAAAAAAAAAAAAAA"
	for _, bad := range []string{
		"", "flinv2:h:1:" + pin + ":" + code, "flinv1:h:7401:" + pin, "flinv1::7401:" + pin + ":" + code,
		"flinv1:h:0:" + pin + ":" + code, "flinv1:h:70000:" + pin + ":" + code, "flinv1:h:x:" + pin + ":" + code,
		"flinv1:h:7401:" + pin[:62] + ":" + code, "flinv1:h:7401:" + strings.Repeat("zz", 32) + ":" + code,
		"flinv1:h:7401:" + pin + ":short", "flinv1:h:7401:" + pin + ":" + code + "!", "flinv1:h/x:7401:" + pin + ":" + code,
		"flinv1:u@h:7401:" + pin + ":" + code,
	} {
		if _, err := ParseInvite(bad); err == nil {
			t.Errorf("%q parsed", bad)
		}
	}
}
