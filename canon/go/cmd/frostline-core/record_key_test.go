package main

import (
	"errors"
	"strings"
	"testing"

	"frostline/schema"
)

func TestRecordKeyBindsPathAndUIDAcrossActions(t *testing.T) {
	t.Parallel()
	path, other := "/caller/take", "/caller/other"
	yes := true
	key, action, err := recordKey(1000, &schema.RecordArgs{Out: &path, Background: &yes})
	if err != nil || action != recordBackground {
		t.Fatalf("start: action=%v error=%v", action, err)
	}
	for _, test := range []struct {
		args   schema.RecordArgs
		action recordAction
	}{
		{schema.RecordArgs{Out: &path, Stop: &yes}, recordStop},
		{schema.RecordArgs{Out: &path, Status: &yes}, recordStatus},
	} {
		got, action, err := recordKey(1000, &test.args)
		if err != nil || action != test.action || got != key {
			t.Fatalf("lookup: key=%q action=%v error=%v", got, action, err)
		}
	}
	for _, test := range []struct {
		path string
		uid  uint32
	}{{path, 1001}, {other, 1000}} {
		got, _, err := recordKey(test.uid, &schema.RecordArgs{Out: &test.path, Stop: &yes})
		if err != nil || got == key {
			t.Fatalf("isolation: key=%q error=%v", got, err)
		}
	}
}

func TestRecordKeyRejectsImplicitOrAmbiguousRequests(t *testing.T) {
	t.Parallel()
	yes, absolute := true, "/caller/take"
	for _, path := range []string{"", "-", "relative", "/", "/caller/../take", "/caller//take", "/caller/take/", "/caller/a\x00b", "/" + strings.Repeat("x", 4095)} {
		_, _, err := recordKey(1000, &schema.RecordArgs{Out: &path, Status: &yes})
		if !errors.Is(err, errRecordKey) {
			t.Errorf("accepted %q: %v", path, err)
		}
	}
	for _, args := range []*schema.RecordArgs{
		nil,
		{Status: &yes},
		{Out: &absolute},
		{Out: &absolute, Background: &yes, Stop: &yes},
		{Out: &absolute, Stop: &yes, Status: &yes},
	} {
		_, _, err := recordKey(1000, args)
		if !errors.Is(err, errRecordKey) {
			t.Errorf("accepted %+v: %v", args, err)
		}
	}
}
