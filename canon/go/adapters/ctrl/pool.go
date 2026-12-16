package ctrl

import (
	"sync"
	"time"

	"frostline/domain/model"
)

// maxPooled bounds the sockets the pool keeps open, not the devices it serves: the box admits devices by its load, and a
// device past the bound only costs a dial when its turn comes (Drop).
const maxPooled = 64

type pooled[E comparable] struct {
	used     time.Time
	endpoint E
	client   Client
}

// Pool keeps one persistent control connection for each device. The zero value is ready to use.
type Pool[E comparable] struct {
	connections map[model.DeviceID]*pooled[E]
	mu          sync.Mutex
}

// Client reuses a connection only for the endpoint resolved from live host state. endpoint names it; dial opens it.
func (p *Pool[E]) Client(device model.DeviceID, endpoint E, dial Dial) Client {
	p.mu.Lock()
	now := time.Now()
	prior := p.connections[device]
	if prior != nil && prior.endpoint == endpoint {
		prior.used = now
		p.mu.Unlock()
		return prior.client
	}
	if p.connections == nil {
		p.connections = make(map[model.DeviceID]*pooled[E])
	}
	var evicted *pooled[E]
	if prior == nil && len(p.connections) >= maxPooled {
		var oldest model.DeviceID
		for key, entry := range p.connections {
			if evicted == nil || entry.used.Before(evicted.used) {
				evicted = entry
				oldest = key
			}
		}
		delete(p.connections, oldest)
	}
	client := NewPersistent(dial)
	p.connections[device] = &pooled[E]{endpoint: endpoint, client: client, used: now}
	p.mu.Unlock()
	if prior != nil {
		prior.client.Retire() // the device's endpoint was replaced: a call still bound to it is stale
	}
	if evicted != nil {
		evicted.client.Drop() // only over the bound: a call still using it goes on
	}
	return client
}

// Close retires every connection.
func (p *Pool[E]) Close() {
	p.mu.Lock()
	connections := p.connections
	p.connections = nil
	p.mu.Unlock()
	for _, entry := range connections {
		entry.client.Retire()
	}
}
