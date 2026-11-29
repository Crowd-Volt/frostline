package main

import (
	"context"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/service"
)

// The service maps a member's device name into their namespace before anything reads it: the rules, a native handler
// and the forwarded legacy verb all see u<uid>-NAME. An admin's names stay as they are.
func TestAMembersDeviceNameIsMappedForHandlersAndTheLegacyVerb(t *testing.T) {
	t.Parallel()
	uid, gid, name := me(t)
	mine := "u" + strconv.Itoa(int(uid)) + "-b"
	for _, tc := range []struct {
		who, want string
		admin     bool
	}{{who: "member", want: mine}, {who: "admin", want: "b", admin: true}} {
		t.Run(tc.who, func(t *testing.T) {
			var mu sync.Mutex
			var native []string
			handler := func(_ context.Context, c *service.Request) (service.Reply, error) {
				mu.Lock()
				defer mu.Unlock()
				native = append(native, string(c.Device))
				return service.Reply{Code: 0}, nil
			}
			for _, impl := range []string{"native", "legacy"} {
				var handlers map[string]service.Handler
				if impl == "native" {
					handlers = map[string]service.Handler{"tap": handler}
				}
				b := newBoxWith(t, true, time.Second, handlers)
				if tc.admin {
					g := "frostline-users:x:" + strconv.Itoa(int(gid)) + ":alice," + name + "\nfrostline-admin:x:4999:" + name + "\n"
					must(t, os.WriteFile(filepath.Join(filepath.Dir(b.state), "group"), []byte(g), 0o600))
				}
				dir := filepath.Join(b.state, "frostline-agent", "devices", tc.want)
				must(t, os.MkdirAll(dir, 0o700))
				must(t, b.owners.SetOwner(t.Context(), sqlite.OwnerDevice, tc.want, name))
				r := roundTrip(t, b.sock, call("tap", "b", `{"x":10,"y":20}`, nil))
				if r.exit == nil {
					t.Fatalf("%s: %+v", impl, r)
				}
				if impl == "legacy" && !strings.HasPrefix(r.out, "argv:--device "+tc.want+" tap ") {
					t.Fatalf("legacy verb: %q %q", r.out, r.errText)
				}
			}
			mu.Lock()
			defer mu.Unlock()
			if len(native) != 1 || native[0] != tc.want {
				t.Fatalf("native handler saw %q, want %q", native, tc.want)
			}
		})
	}
}
