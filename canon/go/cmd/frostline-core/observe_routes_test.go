package main

import (
	"context"
	"fmt"
	"strings"
	"testing"

	"frostline/adapters/ctrl"
	"frostline/adapters/hostfacts"
	"frostline/api/wire"
)

func TestObservationHandlersMatchNativeCatalog(t *testing.T) {
	t.Parallel()
	handlers := observationHandlers("", &legacyBridge{}, 0)
	for name, entry := range catalog().Verbs {
		if name == "_blob" || name == "_owner" || name == "_session" || name == "_enroll" || name == "tap" || name == "swipe" || name == "key" || name == "gesture" || name == "live" || name == "scene" || name == "type" || name == "logs" || strings.HasPrefix(name, "app ") || strings.HasPrefix(name, "device ") || strings.HasPrefix(name, "state ") || name == "app" || name == "device" || name == "state" || name == "_ps" || name == "_admit" || name == "forward" || name == "down" || name == "up" || name == "doctor" || name == "relaunch" || name == "record" || name == "version" || name == "wait" || name == "stats" || name == "status" || name == "test" || name == "flow" || name == "fork" {
			delete(handlers, name)
			continue // served by the core's own handlers (coreNatives), by the native input verbs (tap_linux.go) or by the logs late handler or by the lifecycle reads (lifecycleNatives), not observation verbs
		}
		if (entry.Impl == "go") != (handlers[name] != nil) {
			t.Errorf("%s catalog implementation %q disagrees with the handler map", name, entry.Impl)
		}
		delete(handlers, name)
	}
	if len(handlers) != 0 {
		t.Fatalf("handlers missing from catalog: %v", handlers)
	}
}

func TestObservationErrorsPreserveClasses(t *testing.T) {
	t.Parallel()
	cases := []struct {
		input error
		code  wire.Code
		exit  int
	}{
		{hostfacts.ErrNoControlSession, wire.CodeNoSession, 3},
		{&ctrl.RemoteError{Code: "no-session"}, wire.CodeNoSession, 3},
		{ctrl.ErrStale, wire.CodeStaleSession, 3},
		{context.DeadlineExceeded, wire.CodeDeadline, 5},
		{&ctrl.RemoteError{Code: "timeout"}, wire.CodeDeadline, 5},
		{&ctrl.RemoteError{Code: "busy"}, wire.CodeBusy, 4},
		{&ctrl.RemoteError{Code: "device-failed"}, wire.CodeDeviceFailure, 20},
		{&ctrl.RemoteError{Code: "not-found"}, wire.CodeEvidenceUnavailable, 21},
	}
	for _, tc := range cases {
		got := captureFailure("", fmt.Errorf("observe: %w", tc.input))
		if got.Code != tc.exit || got.Err == nil || got.Err.Code != tc.code {
			t.Errorf("%v: got %+v, want %s exit %d", tc.input, got, tc.code, tc.exit)
		}
	}
}
