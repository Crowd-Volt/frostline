package main

import "testing"

func TestClaimBoundWait(t *testing.T) {
	for _, tc := range []struct {
		name          string
		deadline, now float64
		wait          float64
		expired       bool
	}{
		{"plain session", 0, 100, 5, false},
		{"bound later than next wake", 110, 100, 5, false},
		{"bound before next wake", 102, 100, 2, false},
		{"at bound", 100, 100, 0, true},
		{"past bound", 99, 100, 0, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s := supervisor{rec: map[string]any{"claim_bound_end": tc.deadline}}
			wait, expired := s.claimBoundWait(tc.now, 5)
			if wait != tc.wait || expired != tc.expired {
				t.Fatalf("claimBoundWait = %g, %t; want %g, %t", wait, expired, tc.wait, tc.expired)
			}
		})
	}
}
