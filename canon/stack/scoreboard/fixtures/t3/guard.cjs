// lab 4 L4-0124: loaded into `t3 serve` (NODE_OPTIONS=--require): every outbound TCP connection that is not to this machine's
// loopback is refused and counted (WORK/blocked.json). The server is never connected to another service (update checks,
// catalogs, telemetry); the fixture needs only 127.0.0.1.
const net = require('node:net')
const fs = require('node:fs')
const LOOPBACK = new Set(['127.0.0.1', '::1', 'localhost', '::ffff:127.0.0.1'])
const blocked = {}
const out = process.env.FROSTLINE_FIXTURE_BLOCKED
const connect = net.Socket.prototype.connect
net.Socket.prototype.connect = function (...args) {
  const first = Array.isArray(args[0]) ? args[0][0] : args[0]
  const host = first !== null && typeof first === 'object' ? (first.path ? null : (first.host ?? 'localhost'))
    : (typeof args[1] === 'string' ? args[1] : 'localhost')
  if (host !== null && !LOOPBACK.has(host)) {
    blocked[host] = (blocked[host] || 0) + 1
    if (out) { try { fs.writeFileSync(out, JSON.stringify(blocked)) } catch {} }
    process.nextTick(() => this.destroy(new Error('frostline fixture: no network beyond 127.0.0.1')))
    return this
  }
  return connect.apply(this, args)
}
if (out) { try { fs.writeFileSync(out, JSON.stringify(blocked)) } catch {} }
