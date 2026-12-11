package agentdevice

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"time"
)

// Leases are a local record only (SEC LOW-7): a 128-bit random id, the tenant and run the client named, and an expiry. They
// are not exclusive (the core's per-device input lock serialises input) and they never reach the core: ending a lease never
// calls down. A lease is bound to the session that first uses it, and that session then needs the matching id.

const (
	defaultLeaseTTL = 5 * time.Minute
	minLeaseTTL     = 5 * time.Second
	maxLeaseTTL     = time.Hour
	maxLeases       = 64
	leaseBackend    = "ios-simulator" // a lease's backend when the client names none: the bound device is an iOS simulator
)

type lease struct {
	created  time.Time
	beat     time.Time
	expires  time.Time
	id       string
	tenantID string
	runID    string
	backend  string
	ttl      time.Duration
}

type leaseParams struct {
	TTLMs    *int64 `json:"ttlMs"`
	LeaseTTL *int64 `json:"leaseTtlMs"` // the name the clients send; ttlMs is the older one
	Session  string `json:"session"`
	TenantID string `json:"tenantId"`
	RunID    string `json:"runId"`
	LeaseID  string `json:"leaseId"`
	Backend  string `json:"backend"`
	Asked    string `json:"leaseBackend"` // the name the clients send; backend is the older one
	Token    string `json:"token"`
}

func (l *lease) wire() map[string]any {
	return map[string]any{"leaseId": l.id, "tenantId": l.tenantID, "runId": l.runID, "backend": l.backend,
		"createdAt": l.created.UnixMilli(), "heartbeatAt": l.beat.UnixMilli(), "expiresAt": l.expires.UnixMilli()}
}

func leaseRefusal(reason, message string) *rpcError {
	return &rpcError{Code: codeUnauthorized, Message: message, Reason: reason}
}

// leaseCall answers agent_device.lease.allocate|heartbeat|release.
func (a *Adapter) leaseCall(action string, raw json.RawMessage) (any, error) {
	var p leaseParams
	var fields map[string]json.RawMessage
	if len(raw) > 0 && (json.Unmarshal(raw, &p) != nil || json.Unmarshal(raw, &fields) != nil) {
		return nil, invalid("lease params must be an object", "invalid_params")
	}
	if p.TTLMs == nil {
		p.TTLMs = p.LeaseTTL
	}
	if p.Backend == "" {
		p.Backend = p.Asked
	}
	if action == "allocate" {
		if refused := a.targetRefusal(fields, true); refused != nil { // nothing is recorded for a refused allocation
			return nil, refused
		}
	}
	if len(p.TenantID) > 128 || len(p.RunID) > 128 || len(p.Backend) > 64 {
		return nil, invalid("tenantId, runId and backend are short names", "invalid_params")
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	a.expireLeases()
	now := a.now()
	switch action {
	case "allocate":
		if len(a.leases) >= maxLeases {
			return nil, &rpcError{Code: codeFailed, Message: "too many leases are open on this adapter"}
		}
		ttl := defaultLeaseTTL
		if p.TTLMs != nil {
			ttl = min(max(time.Duration(*p.TTLMs)*time.Millisecond, minLeaseTTL), maxLeaseTTL)
		}
		backend := leaseBackend // targetRefusal took any backend that is not iOS
		if p.Backend != "" {
			backend = p.Backend
		}
		var raw [16]byte
		_, _ = rand.Read(raw[:])
		l := &lease{id: hex.EncodeToString(raw[:]), tenantID: p.TenantID, runID: p.RunID, backend: backend, created: now, beat: now,
			expires: now.Add(ttl), ttl: ttl}
		a.leases[l.id] = l
		return map[string]any{"lease": l.wire(), "reused": false}, nil
	case "heartbeat":
		l := a.leases[p.LeaseID]
		if l == nil {
			return nil, leaseRefusal("LEASE_NOT_FOUND", "no open lease has that id")
		}
		if p.TTLMs != nil {
			l.ttl = min(max(time.Duration(*p.TTLMs)*time.Millisecond, minLeaseTTL), maxLeaseTTL)
		}
		l.beat, l.expires = now, now.Add(l.ttl)
		return map[string]any{"lease": l.wire()}, nil
	case "release":
		_, open := a.leases[p.LeaseID]
		a.dropLease(p.LeaseID)
		return map[string]any{"released": open}, nil
	}
	return nil, unsupported("the lease call " + action)
}

// checkLease applies a request's lease id: a session bound to a lease needs that id; an id must name an open lease.
func (a *Adapter) checkLease(s *session, id string) error {
	a.expireLeases()
	if id == "" {
		if s.lease != "" {
			return leaseRefusal("LEASE_SCOPE_REQUIRED", "this session is bound to a lease; send its lease id")
		}
		return nil
	}
	if a.leases[id] == nil {
		return leaseRefusal("LEASE_NOT_FOUND", "no open lease has that id")
	}
	if s.lease != "" && s.lease != id {
		return leaseRefusal("LEASE_SCOPE_MISMATCH", "this session is bound to another lease")
	}
	s.lease = id
	return nil
}

func (a *Adapter) expireLeases() {
	now := a.now()
	for id, l := range a.leases {
		if !now.Before(l.expires) {
			a.dropLease(id)
		}
	}
}

// dropLease forgets a lease and every session bound to it.
func (a *Adapter) dropLease(id string) {
	delete(a.leases, id)
	for name, s := range a.sessions {
		if s.lease == id {
			delete(a.sessions, name)
		}
	}
}

// endLeases ends every lease (the launch is ending).
func (a *Adapter) endLeases() {
	for id := range a.leases {
		a.dropLease(id)
	}
}
