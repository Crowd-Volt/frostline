package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/principal"
	"frostline/service"
)

// treeSessionID is a session id that is a plain file name, as the run folders and stop files take it (hostfacts sessionIDRE).
var treeSessionID = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`)

// treeStopWhy is who asks a tree's stop, as its stop note names it.
const treeStopWhy = "lab route: the tree's own launch" //nolint:gosec // words, not a credential

// TreeStop is the lab route's stop (`frostline-core stop`, cli/labstop): a lab tree's launch runs as the developer, with its
// state in the tree's own folders, which the account's core does not serve, so the tree's own built core stops it in one
// process, as the developer. It is `down` on the solo device with the Stopper on the tree's state (Down.one: the stop asked, the
// wait for the supervisor, the record's end, the teardown), and only for a session whose run is one of the tree's (runs): the
// record is the account core's, which an installed kit's session shares. Nothing of the tree to stop is a success: the lab
// scripts call it after every launch, however it ended. SESSION, when given, is the only session it stops. The answer is the
// fields of the CLI's object, and ok.
func (h *Down) TreeStop(ctx context.Context, caller principal.Principal, runs, session string, timeout float64) (map[string]json.RawMessage, bool) {
	res := h.treeStop(ctx, caller, runs, session, timeout)
	out := make(map[string]json.RawMessage, len(res))
	for k, v := range res {
		out[k] = mustRaw(v)
	}
	ok, _ := res["ok"].(bool)
	return out, ok
}

func (h *Down) treeStop(ctx context.Context, caller principal.Principal, runs, session string, timeout float64) map[string]any {
	started := h.now()
	if !ValidStopTimeout(timeout) { // the entry checks it too; a caller that does not must not reach a time.Duration with it
		return treeFailure(cliFail("usage", fmt.Sprintf("the stop's timeout is a number of seconds above 0 and at most %d (got %v)", MaxStopTimeout, timeout), nil))
	}
	cur, err := h.read(ctx, soloKey)
	if err != nil {
		return treeFailure(failureOf(err))
	}
	if cur == nil || (session != "" && cur.id != session) || !treeSessionID.MatchString(cur.id) || strings.Contains(cur.id, "..") ||
		str(cur.doc, "run") != filepath.Clean(runs)+"/"+cur.id {
		return map[string]any{"ok": true, "already": true, "session": nilIfEmpty(session), "current": cur.value("id"),
			"message": "nothing of this tree to stop"}
	}
	c := &service.Request{Caller: service.Caller{Principal: caller}}
	ask := lifecycle.DownAsk{Session: cur.id} // the session read here, never a newer one an `up` put on the device since
	res, err := h.one(ctx, c, "", ask, downOpts{why: treeStopWhy, timeout: timeout, wait: true, noRefill: true, tree: true}, started)
	if err != nil {
		return treeFailure(failureOf(err))
	}
	return res
}

// treeFailure is a refusal as the tree's stop prints it: the CLI's object of the class, its words and fields.
func treeFailure(f *service.Failure) map[string]any {
	out := map[string]any{}
	for k, v := range f.Fields {
		var x any
		if json.Unmarshal(v, &x) == nil {
			out[k] = x
		}
	}
	out["ok"], out["error"], out["message"] = false, string(f.Class), f.Message
	if f.Next != "" {
		out["next"] = f.Next
	}
	return out
}

// TreeJudge is the supervisor judge of a process with no store of its own: the host's processes (a supervisor runs while its
// pid still has the pidfs inode the record names, events.Runs) and boot, at each read.
func TreeJudge() service.Judge {
	return service.Judge{Now: time.Now(), BootID: service.HostBootID()}
}
