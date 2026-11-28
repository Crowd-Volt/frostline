package rn

import (
	"bytes"
	"context"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

// readyWrite is the front's ready signal. `ready` means the manifest is held (a request is answered at once); `pass` and
// `plain` that the upstream answered something the hold does not keep; `waiting` and `failed` say what and why. The
// one-call loop waits on it (bounded) before opening the launcher.
func (f *Front) readyWrite(state, detail string, extra ...kv) {
	rec := newOdict(kv{k: "state", v: state}, kv{k: "detail", v: detail}, kv{k: "upstream", v: f.UpstreamName()},
		kv{k: "at", v: pyRound(f.clock(), 3)})
	rec.update(extra...)
	f.logMu.Lock()
	f.ready.merge(rec)
	snapshot := f.ready.clone()
	f.logMu.Unlock()
	if f.readyPath != "" {
		_ = replacePrivate(f.readyPath, []byte(dumps(snapshot)+"\n"))
	}
	f.log("ready "+state+" "+dumps(rec), true)
}

// prewarmWrite records the prewarm receipt in its file and in the app state.
func (f *Front) prewarmWrite(rec *odict) {
	if f.prewarmPath != "" {
		_ = replacePrivate(f.prewarmPath, []byte(dumps(rec)+"\n"))
	}
	f.logMu.Lock()
	f.app.prewarm = rec.clone()
	f.logMu.Unlock()
}

// variantPrefixes are the bundle query fields that select a variant, for the receipt.
var variantPrefixes = []string{"transform.", "unstable_", "dev", "minify", "lazy"}

// manifestStart fetches the manifest itself with the front's own long deadline, holds it for the device's requests and
// marks ready; then, with a prewarm file, requests the manifest's exact launchAsset once so the first device bundle
// request is warm. It returns the receipt.
func (f *Front) manifestStart(ctx context.Context) *odict {
	t0 := f.clock()
	name := f.UpstreamName()
	rec := newOdict(kv{k: "state", v: "manifest"}, kv{k: "upstream", v: name}, kv{k: "started", v: pyRound(t0, 3)}, kv{k: "seconds", v: pyFloat(0)})
	f.prewarmWrite(rec)
	finish := func(state string, extra ...kv) *odict {
		rec.set("state", state)
		rec.set("seconds", pyRound(f.clock()-t0, 1))
		rec.update(extra...)
		f.prewarmWrite(rec)
		f.log("prewarm "+dumps(rec), true)
		return rec.clone()
	}
	hdrs := headers{{k: "expo-platform", v: "ios"}, {k: "accept", v: "application/expo+json,application/json"}, {k: "accept-encoding", v: "identity"}}
	sorted := headers{hdrs[1], hdrs[2], hdrs[0]}
	host := f.public() + ":" + strconv.Itoa(f.upstreamPort) // the address the device itself dials: part of the request key
	res, err := f.upstreamGet(ctx, []byte("/"), sorted, f.tun.manifestFetch, nil, host, f.tun.maxBody+(1<<16))
	if err != nil {
		why := "nothing answers at " + name + " (" + strerror(err) + ")"
		f.readyWrite("failed", why)
		return finish("failed", kv{k: "error", v: why})
	}
	if res.body == nil {
		why := name + " answered the manifest with an incomplete response (bad framing or over the cap)"
		f.readyWrite("failed", why)
		return finish("failed", kv{k: "error", v: why})
	}
	status := res.status
	man := manifestDoc(res.body)
	url := ""
	if man != nil {
		url = manifestLaunch(man)
	}
	var held *manifestRec
	if status == 200 && url != "" {
		held = f.storeManifest([]byte("/"), append(append(headers(nil), hdrs...), header{k: "host", v: host}), res.head, res.body)
	}
	switch {
	case status == 200 && url != "" && held != nil:
		rec.set("manifest_seconds", pyRound(f.clock()-t0, 1))
		f.readyWrite("ready", "the manifest is held ("+strconv.Itoa(len(res.body))+" bytes; launchAsset "+cut(url, 120)+")",
			kv{k: "manifest_status", v: status})
	case status == 200 && url != "":
		// a manifest the hold did not keep (over the budget): it passes through untouched; ready must not promise a copy
		f.readyWrite("pass", "the manifest is not held (the hold budget): it passes through untouched; the launcher talks to "+name+" directly",
			kv{k: "manifest_status", v: status})
	case status == 200 && man != nil:
		// a 200 whose body parses but is not a manifest with a launchAsset: a bare React Native packager, or something else
		f.readyWrite("plain", name+" answered 200 but not a manifest with a launchAsset (a bare React Native packager, or not Metro): nothing is held",
			kv{k: "manifest_status", v: status})
		return finish("skipped", kv{k: "manifest_status", v: status},
			kv{k: "reason", v: name + " did not answer an Expo manifest with a launchAsset (a bare React Native packager, or not Metro): " +
				"nothing to prewarm, the app builds its bundle on first request"})
	default:
		suffix := ""
		if status == 200 {
			suffix = " with a body that is not a manifest"
		}
		f.readyWrite("failed", name+" answered "+statusText(status)+suffix+" for the manifest", kv{k: "manifest_status", v: statusValue(status)})
	}
	if status != 200 || url == "" {
		return finish("skipped", kv{k: "manifest_status", v: statusValue(status)},
			kv{k: "reason", v: name + " answered " + statusText(status) + " for the manifest: nothing to prewarm"})
	}
	if f.prewarmPath == "" {
		return finish("done", kv{k: "bytes", v: 0}, kv{k: "status", v: 200}, kv{k: "note", v: "manifest held; the bundle prewarm is off for this route"})
	}
	return f.prewarmBundle(ctx, rec, url, t0, finish)
}

// prewarmBundle asks Metro for the bundle the manifest names, reading its progress, so the app's own request is warm.
func (f *Front) prewarmBundle(ctx context.Context, rec *odict, url string, t0 float64, finish func(string, ...kv) *odict) *odict {
	_, rest, _ := strings.Cut(url, "://")
	path := "/"
	if _, after, ok := strings.Cut(rest, "/"); ok {
		path = "/" + after
	}
	_, query, _ := strings.Cut(path, "?")
	variant := newOdict()
	for _, pair := range strings.Split(query, "&") {
		k, v, _ := strings.Cut(pair, "=")
		for _, p := range variantPrefixes {
			if strings.HasPrefix(k, p) {
				variant.set(k, v)
				break
			}
		}
	}
	rec.update(kv{k: "state", v: "bundling"}, kv{k: "url", v: url}, kv{k: "path", v: cut(path, 400)}, kv{k: "variant", v: variant})
	f.prewarmWrite(rec)
	raw, ok := encodeLatin1(path)
	if !ok {
		return newOdict(kv{k: "state", v: "failed"}, kv{k: "error", v: "'latin-1' codec can't encode the bundle path"})
	}
	limit := f.tun.prewarm.Seconds()
	n, found, inner, last := 0, false, 0, 0.0
	var tail []byte
	onData := func(chunk []byte) error {
		if f.clock()-t0 > limit {
			return errTimedOut
		}
		n += len(chunk)
		tail = append(tail, chunk...)
		if len(tail) > 8192 {
			tail = append([]byte(nil), tail[len(tail)-8192:]...)
		}
		if !found {
			if i := bytes.Index(chunk, []byte("X-Http-Status: ")); i >= 0 {
				if v, ok := pyInt(chunk[i+15:min(i+18, len(chunk))], 10); ok && v >= 0 && v < 1<<31 {
					inner, found = int(v), true
				}
			}
			if j := bytes.LastIndex(chunk, []byte(`{"done":`)); j >= 0 {
				if k := bytes.IndexByte(chunk[j:], '}'); k >= 0 && utf8.Valid(chunk[j:j+k+1]) {
					if v, err := loads(string(chunk[j : j+k+1])); err == nil {
						if d, ok := v.(*odict); ok {
							rec.update(kv{k: "modules_done", v: d.get("done")}, kv{k: "modules_total", v: d.get("total")})
						}
					}
				}
			}
		}
		if now := f.clock(); now-last >= 0.5 {
			last = now
			rec.update(kv{k: "seconds", v: pyRound(now-t0, 1)}, kv{k: "bytes", v: n})
			f.prewarmWrite(rec)
		}
		return nil
	}
	res, err := f.upstreamGet(ctx, raw, headers{{k: "Accept", v: "multipart/mixed"}}, f.tun.prewarm, onData, "", -1)
	if err != nil {
		if isTimeout(err) {
			return finish("timeout", kv{k: "bytes", v: n}, kv{k: "error", v: "Metro had not finished the bundle after " + strconv.Itoa(int(limit)) +
				" s; retry once the packager has finished the bundle"})
		}
		return finish("failed", kv{k: "bytes", v: n}, kv{k: "error", v: strerror(err) + " while Metro built the bundle"})
	}
	code := res.status
	if found {
		code = inner
	}
	if code == 200 {
		return finish("done", kv{k: "bytes", v: n}, kv{k: "status", v: 200})
	}
	why := "Metro answered " + statusText(code) + " for the bundle: " + metroErrorText(tail)
	f.event("error", "Metro at "+f.UpstreamName()+" cannot build the bundle the app will ask for: "+why)
	return finish("failed", kv{k: "bytes", v: n}, kv{k: "status", v: statusValue(code)}, kv{k: "error", v: why})
}

// Prewarm is the launch's wait for the manifest hold and the bundle prewarm, bounded by limit. The result's "state" is
// done, skipped, failed or timeout; a timed-out prewarm keeps running behind the answer until ctx or the front ends.
func (f *Front) Prewarm(ctx context.Context, limit time.Duration) Answer {
	result := make(chan *odict, 1)
	run, cancel := context.WithCancel(ctx)
	ending := f.base.Done()
	f.wg.Add(2)
	go func() { // the front's end cancels a prewarm that runs on behind a timed-out answer
		defer f.wg.Done()
		select {
		case <-ending:
			cancel()
		case <-run.Done():
		}
	}()
	go func() {
		defer f.wg.Done()
		defer cancel()
		result <- f.manifestStart(run)
	}()
	timer := time.NewTimer(limit)
	defer timer.Stop()
	select {
	case r := <-result:
		return r.toMap()
	case <-timer.C:
	case <-ctx.Done():
	}
	return map[string]any{"state": "timeout", "error": "Metro did not finish prewarming within " + pyG(limit.Seconds()) + " s"}
}

// HealthLoop watches Metro until ctx ends. A Metro that stops answering may come back as a different process (another
// project, another runtime): a check that does not answer, confirmed once a second later, drops every held copy. Every
// tick also prunes copies past the staleness window, so `ready` never outlives the last servable copy.
func (f *Front) HealthLoop(ctx context.Context) {
	for {
		if !wait(ctx, f.tun.health) {
			return
		}
		f.pruneManifests()
		ok := f.checkUpstream(ctx).Answering
		f.manMu.Lock()
		held := len(f.manifests)
		f.manMu.Unlock()
		if ok || held == 0 {
			continue
		}
		if !wait(ctx, time.Second) { // confirm: one refused or timed-out check can be a busy blip
			return
		}
		if !f.checkUpstream(ctx).Answering {
			f.dropAll("Metro at " + f.UpstreamName() + " stopped answering (a restarted Metro may serve a different project)")
		}
	}
}

// wait is time.sleep(d) that ends early (false) with ctx.
func wait(ctx context.Context, d time.Duration) bool {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-t.C:
		return true
	}
}
