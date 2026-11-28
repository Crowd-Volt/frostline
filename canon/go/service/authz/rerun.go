package authz

// RunRecheck is the recheck Decide leaves to whoever sees live state for a Code Mode or MCP call (RunOwnerOnly) on a
// device its member owns: frostline_core.run_owner_refusal against the session's run owner. The caller vouches that the
// host records say r.Device has a session whose run c.Account owns (service.Sessions.RunOwned); this function does not
// read them. The answer is Allowed only when the same call without RunOwnerOnly is Allowed and the account owns the
// device. In every other case it is Decide's own answer.
func RunRecheck(c Caller, r *Request, f Facts) Verdict {
	answer := Decide(c, r, f)
	if _, deferred := answer.(LegacyOnly); !deferred || !r.RunOwnerOnly || c.Account == "" {
		return answer
	}
	plain := *r
	plain.RunOwnerOnly = false
	if _, allowed := Decide(c, &plain, f).(Allowed); !allowed {
		return answer
	}
	v := &view{f: f}
	if r.Device == "" || v.owner(r.Device) != c.Account || v.err != nil {
		return answer
	}
	return Allowed{ok: true}
}
