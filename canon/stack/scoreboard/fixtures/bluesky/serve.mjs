// lab 4 L4-0124: Bluesky's @atproto/dev-env (PLC, PDS, AppView, Ozone, Bsync) for the scoreboard fixture `bluesky`.
// Our own launcher instead of dev-env's bin: no mock users (their passwords are public), one throwaway account from the
// fixture's secrets file, and every listener pinned to 127.0.0.1 (dev-env's servers listen on all interfaces).
import net from 'node:net'
import fs from 'node:fs'
import { pathToFileURL } from 'node:url'

const listen = net.Server.prototype.listen
net.Server.prototype.listen = function (...args) {
  const a0 = args[0]
  if (a0 !== null && typeof a0 === 'object' && !Array.isArray(a0)) {
    if (a0.path === undefined) args[0] = { ...a0, host: '127.0.0.1' }
  } else if (a0 === undefined || typeof a0 === 'number' || (typeof a0 === 'string' && /^\d+$/.test(a0))) {
    if (typeof args[1] === 'string') args[1] = '127.0.0.1'
    else args.splice(1, 0, '127.0.0.1')
  }
  return listen.apply(this, args)
}

// Never connected to another server: every outbound TCP connection that is not to this machine's loopback is refused (and
// counted). The release app proxies AppView calls to Bluesky's production DID (did:web:api.bsky.app); resolving it would
// fetch https://api.bsky.app/.well-known/did.json. That DID is answered locally below instead.
const LOOPBACK = new Set(['127.0.0.1', '::1', 'localhost', '::ffff:127.0.0.1'])
const blocked = {}
const connect = net.Socket.prototype.connect
net.Socket.prototype.connect = function (...args) {
  const first = Array.isArray(args[0]) ? args[0][0] : args[0]
  const host = first !== null && typeof first === 'object' ? (first.path ? null : (first.host ?? 'localhost'))
    : (typeof args[1] === 'string' ? args[1] : 'localhost')
  if (host !== null && !LOOPBACK.has(host)) {
    blocked[host] = (blocked[host] || 0) + 1
    console.log('frostline-fixture blocked-outbound host=' + host)
    process.nextTick(() => this.destroy(new Error('frostline fixture: no network beyond 127.0.0.1')))
    return this
  }
  return connect.apply(this, args)
}

const dist = process.env.DEVENV_DIR + '/node_modules/@atproto/dev-env/dist/'
const PROD_APPVIEW = 'did:web:api.bsky.app'
const { TestNetwork } = await import(pathToFileURL(dist + 'index.js'))
const { mockMailer } = await import(pathToFileURL(dist + 'util.js'))
const network = await TestNetwork.create({
  pds: { port: 2583, hostname: 'localhost', enableDidDocWithSession: true },
  bsky: { dbPostgresSchema: 'bsky', port: 2584, publicUrl: 'http://localhost:2584', alternateAudienceDids: [PROD_APPVIEW] },
  plc: { port: 2582 },
  ozone: { port: 2587, chatUrl: 'http://localhost:2590', chatDid: 'did:example:chat' },
})
mockMailer(network.pds)
// the app's AppView proxy DID resolves to the local AppView (which accepts that audience: alternateAudienceDids)
const didRes = network.pds.ctx.idResolver.did
const resolve = didRes.resolve.bind(didRes)
didRes.resolve = async (did, ...rest) => did === PROD_APPVIEW ? {
  '@context': ['https://www.w3.org/ns/did/v1'], id: PROD_APPVIEW,
  service: [{ id: '#bsky_appview', type: 'BskyAppView', serviceEndpoint: network.bsky.url },
            { id: '#bsky_notif', type: 'BskyNotificationService', serviceEndpoint: network.bsky.url }],
} : resolve(did, ...rest)
// A feed whose generator belongs to an account this local network does not have (the release app always asks for
// Bluesky's own Discover feed, at://did:plc:z72i7hdynmk6r22z27h6tvur/app.bsky.feed.generator/whats-hot, to mix into a sparse
// Following timeline) is answered as an empty feed. Unanswered, the AppView's 400 "Could not find repo" blocks the timeline.
const known = new Map()
const plcKnows = async (did) => {
  if (!known.has(did)) known.set(did, (await fetch(network.plc.url + '/' + encodeURIComponent(did))).ok)
  return known.get(did)
}
const http = network.pds.server.server
const handlers = http.listeners('request')
http.removeAllListeners('request')
http.on('request', async (req, res) => {
  const m = req.url.startsWith('/xrpc/app.bsky.feed.getFeed?') && /[?&]feed=at%3A%2F%2F(did%3Aplc%3A[a-z0-9]+)/.exec(req.url)
  if (m && !(await plcKnows(decodeURIComponent(m[1])))) {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' })
    res.end('{"feed":[]}')
    return
  }
  for (const h of handlers) h.call(http, req, res)
})
const cred = JSON.parse(fs.readFileSync(process.env.FIXTURE_SECRETS, 'utf8'))
const agent = network.pds.getAgent()
await agent.createAccount({ email: cred.email, handle: cred.identifier, password: cred.password })
await agent.upsertProfile(() => ({ displayName: 'Frostline Fixture' }))
// an adult account that has set its birthdate, as any real one has (else the app opens its Age Assurance screen first)
// a verified email, as a real account has (else the app opens its verify-your-email prompt over the timeline)
const am = network.pds.ctx.accountManager
await am.confirmEmail(agent.session.did, cred.email, await am.createEmailToken(agent.session.did, 'confirm_email'))
// saved feeds: the Following timeline only (with none saved the app adds its defaults, Bluesky's own feed generators, which
// a local AppView does not have: "Could not find repo" over the timeline)
await agent.overwriteSavedFeeds([{ id: 'frostline-following', type: 'timeline', value: 'following', pinned: true }])
await agent.setPersonalDetails({ birthDate: new Date('1990-01-01T00:00:00.000Z') })
await network.processAll()
fs.writeFileSync(process.env.FIXTURE_READY, JSON.stringify({ did: agent.session?.did, pds: network.pds.url, appview: network.bsky.url }))
console.log('frostline-fixture ready')
setInterval(() => fs.writeFileSync(process.env.FIXTURE_READY + '.blocked', JSON.stringify(blocked)), 2000)
