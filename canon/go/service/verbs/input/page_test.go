package inputverbs

import (
	"bytes"
	"context"
	"regexp"
	"slices"
	"testing"

	"frostline/schema"
	"frostline/service"
)

func TestPagerSendsEachPageAsItsOwnSwipe(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	var ids []string
	var flags [][]string
	swipe := func(_ context.Context, c *service.Request) (service.Reply, error) {
		if c.Verb != "swipe" || c.Stdout == nil || c.Commit == nil {
			t.Errorf("a page is its own swipe call: %+v", c)
		}
		ids = append(ids, string(c.RequestID))
		flags = append(flags, c.Args.Flags())
		return service.Reply{}, nil
	}
	page := pagerOver(swipe, &catalog)
	find := &service.Request{Verb: "find", RequestID: "find-1", Stdout: &bytes.Buffer{}}
	for n := 1; n <= 2; n++ {
		if err = page(t.Context(), find, n, 201, 700, 201, 280, 700); err != nil {
			t.Fatal(err)
		}
	}
	if len(ids) != 2 || len(flags) != 2 || ids[0] == ids[1] || ids[0] == "find-1" || !regexp.MustCompile(`^[0-9a-f]{32}$`).MatchString(ids[0]) {
		t.Fatalf("ids %v", ids)
	}
	for _, want := range []string{"--ease", "--no-kick", "--no-wait"} {
		if !slices.Contains(flags[0], want) {
			t.Errorf("a page is sent with %s: %v", want, flags[0])
		}
	}
	if find.Verb != "find" || find.RequestID != "find-1" {
		t.Errorf("the find's own call changed: %+v", find)
	}
}

func TestPagerSaysWhySwipeFailed(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	swipe := func(_ context.Context, c *service.Request) (service.Reply, error) {
		_, _ = c.Stdout.Write([]byte(`{"ok":false,"message":"device is private to its owner"}`))
		return service.Reply{Code: 2}, nil
	}
	err = pagerOver(swipe, &catalog)(t.Context(), &service.Request{Verb: "find", RequestID: "f"}, 1, 1, 2, 3, 4, 700)
	if err == nil || err.Error() != "device is private to its owner" {
		t.Fatalf("error %v", err)
	}
}
