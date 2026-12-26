package lifecycleverbs

import (
	"context"
	"encoding/json"
	"slices"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
)

// The app of a device's record: filed as Runner, and the copy its launch made.
const (
	ownCopy  = "/state/frostline-apps/dev.test.mine-0123456789ab"
	runsMine = `"app":{"bundle_id":"dev.test.mine","source":"/state/apps/Runner.app","dir":"` + ownCopy + `","receipt_sha256":"r1"}`
)

var mine = ownBuild{Path: "/state/apps/Runner.app", Copy: ownCopy, Receipt: "r1", Bundle: "dev.test.mine"} //nolint:gochecknoglobals // a constant

// A fork starts the build its parent runs, not what is filed under the name now, and one whose build is gone starts nothing.
func TestAForkStartsTheBuildOfItsParent(t *testing.T) {
	w := newForkWorld()
	w.records["a-s1"] = `{"state":"ready",` + runsMine + `}`
	store := &fakeStore{copies: map[string]string{ownCopy: "r1"}}
	h := w.handler(t)
	h.Copies, h.AppsDir = store, "/state/apps"
	var given []any
	up := h.Up
	h.Up = func(ctx context.Context, c *service.Request) (service.Reply, error) {
		args, _ := typedArgs[schema.UpArgs](c.Args)
		given = append(given, ctx.Value(ownBuildKey{}), deref(args.App), len(store.let))
		return up(ctx, c)
	}
	fork := func(name string) service.Reply {
		t.Helper()
		reply, err := h.Handle(t.Context(), w.custody(&service.Request{Caller: service.Caller{Principal: member}, Device: "a-s1",
			Reply: wire.ReplyTyped, Args: decoded(t, "fork", `{"name":"`+name+`"}`)}))
		if err != nil {
			t.Fatal(err)
		}
		return reply
	}
	if reply := fork("two"); reply.Err != nil || !slices.Equal(given, []any{mine, "Runner", 0}) || len(store.let) != 1 {
		t.Fatalf("the fork's up was given %v, let go %v: %+v", given, store.let, reply)
	}
	delete(store.copies, ownCopy)
	ups := w.ups
	reply := fork("three")
	if reply.Err == nil || !strings.Contains(reply.Err.Message, "the build that device a-s1 runs is not on this machine any more") || w.ups != ups {
		t.Fatalf("%+v after %d ups", reply, w.ups-ups)
	}
}

// A device that must start again for a WebGL setting starts the build it ran, also when `relaunch --app` gave it that one, and holds
// the copy from before its stop until it is up. When the copy is gone, the device is left running.
func TestARestartStartsTheBuildTheDeviceRan(t *testing.T) {
	record := strings.Replace(restartable, `"app":{"bundle_id":"com.example.a","source":"/apps/A.app"}`, runsMine, 1)
	record = strings.Replace(record, `"bundle":"com.example.a","source":"/apps/A.app"`, `"bundle":"dev.test.mine","source":"/state/apps/Runner.app"`, 1)
	box := restartBox(t, record)
	box.rows["dev.test.mine"] = true
	store := &fakeStore{copies: map[string]string{ownCopy: "r1"}}
	box.relaunch.Add, box.relaunch.AppsDir = &Add{Store: store}, "/state/apps"
	var given any
	letBefore := -1
	up := box.relaunch.Up
	box.relaunch.Up = func(ctx context.Context, c *service.Request) (service.Reply, error) {
		given, letBefore = ctx.Value(ownBuildKey{}), len(store.let)
		return up(ctx, c)
	}
	out, answer := relaunchedOn(t, box.relaunch, "d1")
	if answer["restarted"] != true || given != any(mine) || letBefore != 0 || len(store.let) != 1 {
		t.Fatalf("given %v, let go %d before and %v in all: %s", given, letBefore, store.let, out)
	}
	delete(store.copies, ownCopy)
	box.steps = nil
	out, answer = relaunchedOn(t, box.relaunch, "d1")
	if len(box.steps) != 0 || !strings.Contains(str(answer, "webgl_note"), "the build it runs is not on this machine any more") {
		t.Fatalf("steps %v: %s", box.steps, out)
	}
}

// What an `up` hands the runtime: the very copy beside the name, and an error when another app runs all the same.
func TestAnUpOfAnOwnBuildAsksForItsCopy(t *testing.T) {
	for runs, ok := range map[string]bool{"dev.test.mine": true, "dev.test.other": false} {
		var got ports.BootSpec
		h := &Up{Runtime: &fake.Runtime{BootFn: func(_ ports.RunAs, spec *ports.BootSpec) (ports.Launch, error) {
			got = *spec
			return ports.Launch{Done: fake.ReportOf(`{"ok":true,"session":"s1","state":"ready","app":{"bundle_id":"` + runs + `"}}`)}, nil
		}}}
		reply, err := h.Handle(startingOwn(t.Context(), mine), &service.Request{Caller: service.Caller{Principal: member}, Reply: wire.ReplyTyped,
			Device: "d2", Args: folderArgs(t, "up", `{"app":"Runner"}`)})
		if err != nil {
			t.Fatal(err)
		}
		if got.AppPath != mine.Path || got.AppCopy != mine.Copy || got.AppReceipt != mine.Receipt || got.AppBuild != "" {
			t.Errorf("the runtime was given %+v", got)
		}
		if (reply.Err == nil) != ok {
			t.Errorf("a device that runs %s: %+v", runs, reply)
		}
	}
}

// The words kept of an `up PATH` name the app, as a person would type it, and replay no options that were saved for the name.
func TestAnUploadedAppIsKeptByItsName(t *testing.T) {
	path := "/x/Runner.app"
	words, ok := upWords(&schema.UpArgs{Target: &path}, "/state/apps/Runner.app", 0)
	raw, err := json.Marshal(words)
	if err != nil || !ok || string(raw) != `{"app":"Runner","no_recipe":true}` {
		t.Fatalf("%s, %v, %v", raw, ok, err)
	}
	for what, b := range map[string]ownBuild{
		"iOS's own app":            {Path: "/kit/RuntimeRoot/Applications/Preferences.app", Copy: ownCopy, Receipt: "r1"},
		"a record without a copy":  {Path: "/state/apps/Runner.app", Receipt: "r1"},
		"a copy without a receipt": {Path: "/state/apps/Runner.app", Copy: ownCopy},
	} {
		if _, filed := b.filedIn("/state/apps"); filed {
			t.Errorf("%s would be started from its copy", what)
		}
	}
}
