package devicecg

import "testing"

func TestInText(t *testing.T) {
	yes := []string{
		"0::/user.slice/user-999.slice/user@999.service/app.slice/ios-linux-app-h85-I-x.service\n",
		"0::/system.slice/ios-linux-app-x.service/runner\n",
		"12:pids:/user.slice/ios-linux-app-a.service\n0::/user.slice\n",
	}
	no := []string{
		"0::/user.slice/user-999.slice/user@999.service/app.slice/frostline-gc.service\n",
		"0::/system.slice/frostline-core.service\n",
		"0::/user.slice/x-ios-linux-app-y.service\n",
		"",
	}
	for _, s := range yes {
		if !InText(s) {
			t.Errorf("not seen as a device unit: %q", s)
		}
	}
	for _, s := range no {
		if InText(s) {
			t.Errorf("seen as a device unit: %q", s)
		}
	}
}
