package rn

// The held manifest. A device manifest request is answered from the held copy at once and revalidated behind it. A copy
// is served only to a request identical in the request line, the full query and every request header that is neither
// hop-by-hop/connection-specific nor MEASURED client identity (the dev launcher's per-install expo-dev-client-id and its
// user-agent/accept-language/accept-encoding, unknowable before that launcher's first request). Requests that carry
// credentials or ask for a signature are neither served from nor kept in the hold. A copy is dropped when Metro stops
// answering (the health loop) or a revalidation shows a different project on the same upstream, and `ready` never
// outlives the last servable copy.

import (
	"bytes"
	"context"
	"net"
	"sort"
	"strconv"
	"strings"
)

// hopHeaders are hop-by-hop or connection-specific: never part of a key, never sent on a fetch.
var hopHeaders = []string{"connection", "keep-alive", "proxy-connection", "te", "trailer", "transfer-encoding", "upgrade"}

// clientIdentity is MEASURED client identity rather than representation: not part of a key.
var clientIdentity = []string{"expo-dev-client-id", "user-agent", "accept-language", "accept-encoding"}

// signedRequest are the request fields that can carry credentials or ask for a signature.
var signedRequest = []string{"authorization", "cookie", "proxy-authorization", "signature", "signature-input", "expo-expect-signature"}

// manifestRec is one held answer.
type manifestRec struct {
	project *odict
	key     string
	path    []byte
	headers headers
	head    []byte
	body    []byte
	at      float64
}

// manifestKey is the request line's path and every header that is neither hop-by-hop nor client identity. Host is part
// of it: the priming fetch sends the address the device itself will dial, so both name the same URL.
func manifestKey(path []byte, hdrs headers) string {
	keep := make([]header, 0, len(hdrs))
	for _, h := range hdrs {
		if contains(hopHeaders, h.k) || contains(clientIdentity, h.k) {
			continue
		}
		keep = append(keep, header{k: string(asciiLower([]byte(h.k))), v: string(strip([]byte(h.v)))})
	}
	sort.Slice(keep, func(i, j int) bool {
		if keep[i].k != keep[j].k {
			return keep[i].k < keep[j].k
		}
		return keep[i].v < keep[j].v
	})
	var b strings.Builder
	b.WriteString(strconv.Itoa(len(path)) + ":")
	b.Write(path)
	for _, h := range keep {
		b.WriteString(strconv.Itoa(len(h.k)) + ":" + h.k + strconv.Itoa(len(h.v)) + ":" + h.v)
	}
	return b.String()
}

// manifestHoldable is false for a request with credentials or a signature request on it.
func manifestHoldable(hdrs headers) bool {
	for _, k := range signedRequest {
		if hdrs.has(k) {
			return false
		}
	}
	return true
}

// manifestAdmissible is the ONE hold-admission rule (the prime fetch and the revalidation both call it): a holdable
// request, a body inside the per-copy cap, and a JSON manifest with a launchAsset. nil always means never held.
func (f *Front) manifestAdmissible(hdrs headers, body []byte) *odict {
	if !manifestHoldable(hdrs) || len(body) == 0 || len(body) > f.tun.maxBody {
		return nil
	}
	man := manifestDoc(body)
	if man == nil || manifestLaunch(man) == "" {
		return nil
	}
	return man
}

// manifestDoc is the parsed manifest document: a JSON object, or the JSON part of a multipart body.
func manifestDoc(body []byte) *odict {
	if len(body) == 0 {
		return nil
	}
	text := decodeUTF8(body)
	v, err := loads(text)
	if err != nil {
		i, j := strings.Index(text, "{"), strings.LastIndex(text, "}")
		if i < 0 || i >= j {
			return nil
		}
		if v, err = loads(text[i : j+1]); err != nil {
			return nil
		}
	}
	man, _ := v.(*odict)
	return man
}

// dictOf is (v or {}) for a dict field: nil when it is not a dict.
func dictOf(v any) *odict {
	d, _ := v.(*odict)
	return d
}

// manifestLaunch is the manifest's launchAsset url, "" when it has none.
func manifestLaunch(man *odict) string {
	url, _ := dictOf(man.get("launchAsset")).get("url").(string)
	if !strings.Contains(url, "://") {
		return ""
	}
	return url
}

// manifestProject is the STABLE fields that say which project and configuration a manifest is for. MEASURED: id and
// createdAt are re-generated per request, so they cannot decide identity; these can.
func manifestProject(man *odict) *odict {
	ex := dictOf(dictOf(man.get("extra")).get("expoClient"))
	return newOdict(kv{k: "launch", v: manifestLaunch(man)}, kv{k: "runtime", v: man.get("runtimeVersion")},
		kv{k: "id", v: ex.get("id")}, kv{k: "slug", v: ex.get("slug")}, kv{k: "name", v: ex.get("name")}, kv{k: "version", v: ex.get("version")})
}

// removeHeld drops one key and its bookkeeping. The caller holds manMu.
func (f *Front) removeHeld(key string, revalidating bool) {
	delete(f.manifests, key)
	delete(f.fetching, key)
	if revalidating {
		delete(f.revalidating, key)
	}
	for i, k := range f.manOrder {
		if k == key {
			f.manOrder = append(f.manOrder[:i], f.manOrder[i+1:]...)
			break
		}
	}
}

// storeManifest holds a 200 answer for this request when it is admissible. A copy larger than the whole hold budget is
// never inserted; the insertion, the eviction and the accounting happen under one lock; and a store that leaves a
// servable copy publishes `ready` again.
func (f *Front) storeManifest(path []byte, hdrs headers, head, body []byte) *manifestRec {
	man := f.manifestAdmissible(hdrs, body)
	if man == nil || len(body) > f.tun.maxBytes {
		return nil
	}
	key := manifestKey(path, hdrs)
	rec := &manifestRec{key: key, path: path, headers: append(headers(nil), hdrs...), head: head, body: body, at: f.clock(),
		project: manifestProject(man)}
	f.manMu.Lock()
	if _, ok := f.manifests[key]; !ok {
		f.manOrder = append(f.manOrder, key)
	}
	f.manifests[key] = rec
	order := make([]*manifestRec, 0, len(f.manOrder))
	total := 0
	for _, k := range f.manOrder {
		held, found := f.manifests[k]
		if !found || held == nil {
			continue
		}
		order = append(order, held)
		total += len(held.body)
	}
	sort.SliceStable(order, func(i, j int) bool { return order[i].at < order[j].at })
	dropped := 0
	for len(order) > 0 && (len(f.manifests) > f.tun.maxVariants || total > f.tun.maxBytes) {
		victim := order[0]
		order = order[1:]
		total -= len(victim.body)
		if victim.key != key {
			f.removeHeld(victim.key, true)
			dropped++
		}
	}
	held := len(f.manifests)
	f.manMu.Unlock()
	if dropped > 0 {
		f.event("info", "the manifest hold is over its budget: evicted "+strconv.Itoa(dropped)+" oldest variant(s) ("+strconv.Itoa(held)+
			" held, "+strconv.Itoa(total)+" bytes)")
	}
	f.readyPublishIfHeld()
	return rec
}

func (f *Front) readyState() string {
	f.logMu.Lock()
	defer f.logMu.Unlock()
	return f.ready.str("state")
}

// readyPublishIfHeld publishes `ready` whenever a servable copy exists and the state is not already `ready`.
func (f *Front) readyPublishIfHeld() {
	now := f.clock()
	var rec *manifestRec
	f.manMu.Lock()
	for _, k := range f.manOrder {
		r, found := f.manifests[k]
		if !found || r == nil {
			continue
		}
		if now-r.at <= f.tun.manifestServe && (rec == nil || r.at > rec.at) {
			rec = r
		}
	}
	var body []byte
	if rec != nil {
		body = rec.body
	}
	f.manMu.Unlock()
	if rec == nil {
		return
	}
	if f.readyState() != "ready" {
		launch := ""
		if doc := manifestDoc(body); doc != nil {
			launch = manifestLaunch(doc)
		}
		f.readyWrite("ready", "the manifest is held ("+strconv.Itoa(len(body))+" bytes; launchAsset "+cut(launch, 120)+")",
			kv{k: "manifest_status", v: 200})
	}
}

// readyRefreshAfterHoldChange sends a `ready` whose last servable copy expired, was evicted or was dropped back to
// `waiting` (the next request asks Metro again).
func (f *Front) readyRefreshAfterHoldChange() {
	now := f.clock()
	servable := false
	f.manMu.Lock()
	for _, r := range f.manifests {
		if now-r.at <= f.tun.manifestServe {
			servable = true
		}
	}
	f.manMu.Unlock()
	if f.readyState() == "ready" && !servable {
		f.readyWrite("waiting", "the held manifest is no longer servable (expired or evicted); the next request asks Metro again")
	}
}

// pruneManifests removes copies past the staleness window (with their bookkeeping) and settles `ready`.
func (f *Front) pruneManifests() int {
	now := f.clock()
	f.manMu.Lock()
	var pruned []string
	for _, k := range f.manOrder {
		if r, found := f.manifests[k]; found && r != nil && now-r.at > f.tun.manifestServe {
			pruned = append(pruned, k)
		}
	}
	for _, k := range pruned {
		f.removeHeld(k, true)
	}
	f.manMu.Unlock()
	if len(pruned) > 0 {
		f.log("manifest hold: pruned "+strconv.Itoa(len(pruned))+" expired variant(s)", true)
		f.readyRefreshAfterHoldChange()
	}
	return len(pruned)
}

// findManifest is the copy for this request, by the exact key only: nil when nothing fits, the copy is past the staleness
// window (the expired record is removed), or the request carries credentials or asks for a signature.
func (f *Front) findManifest(path []byte, hdrs headers) *manifestRec {
	if !manifestHoldable(hdrs) {
		return nil
	}
	key := manifestKey(path, hdrs)
	now := f.clock()
	f.manMu.Lock()
	rec := f.manifests[key]
	if rec == nil {
		f.manMu.Unlock()
		return nil
	}
	if now-rec.at <= f.tun.manifestServe {
		c := *rec
		f.manMu.Unlock()
		return &c
	}
	f.removeHeld(key, true)
	at := rec.at
	f.manMu.Unlock()
	f.log("manifest hold: "+latin1(path, -1)+" expired (age "+strconv.FormatFloat(now-at, 'f', 0, 64)+" s); removed", true)
	f.readyRefreshAfterHoldChange()
	return nil
}

// dropAll is a Metro restart or a different project: nothing held may outlive it, and `ready` must not outlive the copy.
func (f *Front) dropAll(reason string) {
	f.manMu.Lock()
	keys := append([]string(nil), f.manOrder...)
	for _, k := range keys {
		f.removeHeld(k, true)
	}
	f.manMu.Unlock()
	if len(keys) > 0 {
		f.event("warn", "held manifests dropped ("+strconv.Itoa(len(keys))+"): "+reason)
	}
	if f.readyState() == "ready" {
		f.readyWrite("waiting", "the held manifest was dropped ("+reason+"); the next request asks Metro again")
	}
}

// manifestHeadersOut is the held answer as it goes to the app: the same bytes Metro sent, de-chunked, with a
// Content-Length; a stored Transfer-Encoding is never replayed.
func manifestHeadersOut(rec *manifestRec) (body, head []byte) {
	var hl [][]byte
	for _, l := range bytes.Split(rec.head, crlf) {
		low := asciiLower(l)
		if bytes.HasPrefix(low, []byte("transfer-encoding:")) || bytes.HasPrefix(low, []byte("content-length:")) ||
			bytes.HasPrefix(low, []byte("connection:")) || bytes.HasPrefix(low, []byte("keep-alive:")) {
			continue
		}
		hl = append(hl, l)
	}
	hl = append(hl, []byte("Content-Length: "+strconv.Itoa(len(rec.body))), []byte("Connection: close"))
	return rec.body, append(bytes.Join(hl, crlf), crlf2...)
}

// fetchHeaders are a held request's headers as a fetch sends them: no hop-by-hop fields, identity encoding.
func fetchHeaders(hdrs headers) headers {
	pairs := make(headers, 0, len(hdrs)+1)
	for _, h := range hdrs {
		if !contains(hopHeaders, h.k) && h.k != "accept-encoding" {
			pairs = append(pairs, h)
		}
	}
	return append(pairs, header{k: "accept-encoding", v: "identity"})
}

// revalidateManifest asks Metro for the same request again, behind the answer the app already got: the same project
// refreshes the copy, a different project or configuration drops every held copy. The same admission rule as the prime
// fetch decides what may be committed, and the budget check and the replacement happen under one lock.
func (f *Front) revalidateManifest(rec *manifestRec) {
	f.background(func(ctx context.Context) { f.revalidate(ctx, rec) })
}

func (f *Front) revalidate(ctx context.Context, rec *manifestRec) {
	name := f.UpstreamName()
	host, _ := rec.headers.get("host")
	res, err := f.upstreamGet(ctx, rec.path, fetchHeaders(rec.headers), f.tun.manifestFetch, nil, host, f.tun.maxBody+(1<<16))
	if err != nil {
		f.log("manifest revalidate: "+name+" did not answer ("+strerror(err)+"); the held copy stands", true)
		return
	}
	if res.status != 200 || res.body == nil {
		why := " without a manifest"
		if res.body == nil {
			why = " with an incomplete response (bad framing or over the cap)"
		}
		f.log("manifest revalidate: "+name+" answered "+statusText(res.status)+why+"; the held copy stands", true)
		return
	}
	fresh := manifestDoc(res.body)
	if len(res.body) == 0 || fresh == nil || manifestLaunch(fresh) == "" {
		f.log("manifest revalidate: "+name+" answered "+statusText(res.status)+" without a manifest; the held copy stands", true)
		return
	}
	freshProject := manifestProject(fresh)
	f.manMu.Lock()
	cur := f.manifests[rec.key]
	changed := cur != nil && !pyEqual(cur.project, freshProject)
	f.manMu.Unlock()
	if changed {
		f.dropAll("Metro now answers a different project or configuration at " + name + " (" + cut(dumps(freshProject), 240) + ")")
		return
	}
	man := f.manifestAdmissible(rec.headers, res.body)
	outcome := ""
	f.manMu.Lock()
	cur = f.manifests[rec.key]
	if cur == nil {
		f.manMu.Unlock()
		return
	}
	others := 0
	for k, r := range f.manifests {
		if k != rec.key {
			others += len(r.body)
		}
	}
	switch {
	case len(res.body) > f.tun.maxBody || others+len(res.body) > f.tun.maxBytes:
		f.removeHeld(rec.key, false)
		outcome = "over-budget"
	case man == nil:
		outcome = "not-admitted"
	default:
		cur.head, cur.body, cur.at, cur.project = res.head, res.body, f.clock(), freshProject
		outcome = "refreshed"
	}
	f.manMu.Unlock()
	switch outcome {
	case "over-budget":
		f.event("warn", "the refreshed manifest at "+name+" is over the hold budget ("+strconv.Itoa(len(res.body))+
			" bytes); the variant was dropped and ready reset")
		if f.readyState() == "ready" {
			f.readyWrite("waiting", "the refreshed manifest was over the hold budget; the next request asks Metro again")
		}
		return
	case "not-admitted":
		f.log("manifest revalidate: "+name+" answered a manifest the hold does not admit; the held copy stands", true)
		return
	}
	differs := !bytes.Equal(res.body, rec.body)
	if differs {
		f.event("info", "the held manifest was refreshed at "+name+": Metro answers it differently now (same project)")
	}
	flag := "0"
	if differs {
		flag = "1"
	}
	f.log("manifest revalidated "+latin1(rec.path, -1)+" changed="+flag, true)
	f.readyPublishIfHeld()
}

// kickManifestFetch fetches a request the hold has no copy for, with the device's own headers and the front's long
// deadline, so the launcher's next try and the ready state have it. The device's own request is relayed meanwhile; a
// signed or credentialed request is not fetched ahead of itself.
func (f *Front) kickManifestFetch(path []byte, hdrs headers) {
	if !manifestHoldable(hdrs) {
		return
	}
	key := manifestKey(path, hdrs)
	now := f.clock()
	f.manMu.Lock()
	if _, held := f.manifests[key]; held || now-f.fetching[key] < 5 {
		f.manMu.Unlock()
		return
	}
	f.fetching[key] = now
	f.manMu.Unlock()
	hdrs = append(headers(nil), hdrs...)
	f.background(func(ctx context.Context) {
		name, p := f.UpstreamName(), latin1(path, -1)
		host, _ := hdrs.get("host")
		res, err := f.upstreamGet(ctx, path, fetchHeaders(hdrs), f.tun.manifestFetch, nil, host, f.tun.maxBody+(1<<16))
		if err != nil {
			f.log("manifest fetch for "+p+": "+name+" did not answer ("+strerror(err)+")", true)
			return
		}
		var rec *manifestRec
		if res.status == 200 && res.body != nil {
			rec = f.storeManifest(path, hdrs, res.head, res.body)
		}
		if rec != nil {
			f.log("manifest fetched ahead for "+p+" ("+strconv.Itoa(len(res.body))+" bytes)", true)
			return
		}
		answer := statusText(res.status)
		if res.body == nil && res.status == 200 {
			answer += " with an incomplete response"
		}
		f.log("manifest fetch for "+p+": "+name+" answered "+answer+" (nothing held)", true)
	})
}

// requestPath is the request line's target ("" when the line has fewer than two spaces).
func requestPath(first []byte, def string) []byte {
	if bytes.Count(first, []byte(" ")) >= 2 {
		return bytes.Split(first, []byte(" "))[1]
	}
	return []byte(def)
}

func sendHeld(conn net.Conn, first []byte, rec *manifestRec) {
	body, head := manifestHeadersOut(rec)
	out := head
	if !bytes.HasPrefix(first, []byte("HEAD")) {
		out = append(append([]byte(nil), head...), body...)
	}
	if _, err := conn.Write(out); err == nil {
		closeWrite(conn)
	}
}

// manifestServe answers a manifest request from a held copy at once and revalidates behind it: true when served. A GET
// gets the stored body, a HEAD the same headers with the body omitted.
func (f *Front) manifestServe(conn net.Conn, first []byte, hdrs headers) bool {
	rec := f.findManifest(requestPath(first, "/"), hdrs)
	if rec == nil {
		return false
	}
	sendHeld(conn, first, rec)
	now := f.clock()
	f.manMu.Lock()
	due := now-f.revalidating[rec.key] >= f.tun.manifestRevalidate
	if due {
		f.revalidating[rec.key] = now
	}
	f.manMu.Unlock()
	if due {
		f.revalidateManifest(rec)
	}
	f.event("info", "the app got the held manifest for "+f.UpstreamName()+" at once (fetched "+strconv.Itoa(int(now-rec.at))+
		" s ago; Metro revalidated behind it)")
	return true
}

// manifestWaitFallback answers from a held copy when Metro has not STARTED answering this request after the manifest wait
// (expo-dev-launcher gives each request about 10 s): not for a request that asks for a signature, only GET and HEAD, and
// only inside the staleness window.
func (f *Front) manifestWaitFallback(conn net.Conn, up *upConn, first []byte, hdrs headers) bool {
	method, _, _ := bytes.Cut(first, []byte(" "))
	if hdrs.has("expo-expect-signature") || (string(method) != "GET" && string(method) != "HEAD") {
		return false
	}
	if up.readable(f.tun.manifestWait) {
		return false
	}
	rec := f.findManifest(requestPath(first, "/"), hdrs)
	if rec == nil {
		return false
	}
	sendHeld(conn, first, rec)
	_ = up.Close()
	f.event("warn", "Metro at "+f.UpstreamName()+" had not answered the app manifest after "+strconv.Itoa(int(f.tun.manifestWait.Seconds()))+
		" s (the dev launcher gives up at about 10 s): the app got the held copy fetched "+strconv.Itoa(int(f.clock()-rec.at))+
		" s ago. A manifest this slow usually means Metro is busy building a bundle")
	return true
}

// HeldManifest is one held copy as ManifestsPublic lists it.
type HeldManifest struct {
	Path    string  `json:"path"`
	Project string  `json:"project"` // the project fields as JSON text
	At      float64 `json:"at"`
	AgeS    float64 `json:"age_s"`
	Bytes   int     `json:"bytes"`
}

// ManifestsPublic lists the held copies: path, when, age, size and project.
func (f *Front) ManifestsPublic() []HeldManifest {
	f.manMu.Lock()
	defer f.manMu.Unlock()
	now := f.clock()
	out := make([]HeldManifest, 0, len(f.manOrder))
	for _, k := range f.manOrder {
		r, found := f.manifests[k]
		if !found || r == nil {
			continue
		}
		out = append(out, HeldManifest{Path: latin1(r.path, -1), At: float64(pyRound(r.at, 3)), AgeS: float64(pyRound(now-r.at, 1)),
			Bytes: len(r.body), Project: dumps(r.project)})
	}
	return out
}
