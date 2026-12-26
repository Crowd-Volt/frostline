package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"regexp"
	"strconv"
	"strings"

	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/internal/netprobe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// adminWords is the way on for an origin only the box administrator can allow.
const adminWords = "Only the box administrator can allow this origin: as root, add the line %s to /etc/frostline/probe-origins " +
	"(a root-owned file in a root-owned directory, no group or world write). A tailnet host (100.64.0.0/10) is allowed " +
	"that way and no other. The box's own tailnet addresses and 100.100.100.0/24 are never allowed."

const maxContainsBytes = 256

var wholeNumber = regexp.MustCompile(`^-?[0-9]+$`)

func adminAllows(origin string) nextstep.Step {
	return nextstep.Words(strings.Replace(adminWords, "%s", origin, 1))
}

// netProbe makes one read-only HTTP(S) request inside the app, to an origin the app has reached on this device or the box
// administrator listed, and answers with its stages. It never reaches metadata, Tailscale's services or this box's own addresses.
func (v *Verbs) netProbe(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "net")
	args, ok := service.TypedArguments(c.Args).(*schema.NetProbeArgs)
	if !ok || args.Url == nil {
		return r.failed(fail("usage", "invalid net probe arguments")), nil
	}
	device, refused, ok := v.openedURL(ctx, c, r, "net")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	method := "GET"
	if args.Method != nil {
		method = *args.Method
	}
	if method != "GET" && method != "HEAD" {
		// argparse's own refusal (choices): a JSON caller reaches the core without the client's parser, so the core holds it
		return r.failed(fail("usage", "argument --method: invalid choice: "+observe.PyRepr(method)+" (choose from 'GET', 'HEAD')")), nil
	}
	result, failed := v.probe(ctx, c, device, *args.Url, method, args.Contains)
	if failed != nil {
		return r.failed(failed), nil
	}
	if result == nil {
		return r.failed(fail("device-failed", "the probe gave no answer")), nil
	}
	if string(result.values["ok"]) == "false" {
		// A probe that did not pass answers with the whole result and the exit of a failed host tool.
		result.set("cmd", "net")
		failed := fail("tool-failed", "Device request or response check failed.")
		failed.After = netLines(result)
		return r.failedWith(failed, result), nil
	}
	return r.finish(result), nil
}

func (v *Verbs) probe(ctx context.Context, c *service.Request, device ports.URLDevice, url, method string, contains *string) (*object, *service.Failure) {
	endpoint, err := netprobe.ParseEndpoint(url)
	if err != nil {
		return nil, fail("usage", "The probe needs an HTTP(S) URL without credentials or spaces.")
	}
	target := endpoint.Origin()
	if contains != nil && (method != "GET" || *contains == "" || len(*contains) > maxContainsBytes) {
		return nil, fail("usage", "--contains needs a GET and 1 to 256 UTF-8 bytes.")
	}
	class := netprobe.Classify(endpoint.Host)
	if class == netprobe.Blocked {
		return nil, fail("usage", "Cloud metadata and special-use addresses are blocked.")
	}
	own, err := v.Probe.OwnTailnet(ctx)
	if err != nil {
		// Fail closed: the device is told these addresses to refuse, so a box that cannot name them sends no probe.
		return nil, fail("tool-failed", "This box's own network addresses could not be read, so no probe was sent.").WithStep(nextstep.Frostline("doctor").Hint("a host tool failed or is missing"))
	}
	if own == nil {
		own = []string{}
	}
	ip, isAddress := netprobe.Address(endpoint.Host)
	if isAddress && netprobe.IsOwn(ip, own) {
		return nil, fail("usage", "A probe never reaches this box's own tailnet address.").WithStep(nextstep.Help("net forward").Hint("run the backend where you run the client: `net forward` brings its port to the device"))
	}
	_, admin := v.Probe.AdminOrigins(ctx)[target]
	if class == netprobe.Restricted && !admin {
		return nil, fail("usage", "The box administrator must authorize probes to this restricted origin.").WithStep(adminAllows(target))
	}
	if !device.ObservedOrigin(ctx, target) {
		return nil, fail("usage", "Probes require an origin observed on this device.")
	}
	payload := newObject()
	payload.set("url", endpoint.URL())
	payload.set("method", method)
	if contains != nil {
		payload.set("contains", *contains)
	} else {
		payload.set("contains", nil)
	}
	payload.set("allow_restricted", admin)
	payload.set("deny", own)
	reply, err := device.Ask(ctx, "net-probe-origin-v1", string(encode(payload)), urlAskTimeout, true)
	if err != nil {
		return nil, readFailure(err)
	}
	var fields map[string]json.RawMessage
	if json.Unmarshal(reply, &fields) != nil {
		fields = map[string]json.RawMessage{}
	}
	var status string
	_ = json.Unmarshal(fields["status"], &status)
	switch status {
	case "busy":
		return nil, fail("busy", "A probe is already running in this app.")
	case "refused":
		return nil, fail("usage", "The device refused an address this origin resolves to: a private, loopback, link-local, tailnet or metadata address.").WithStep(adminAllows(target))
	case "invalid":
		return nil, fail("usage", "The device could not use this probe request.").WithStep(nextstep.Words("check the URL, --method and --contains"))
	case "done":
	default:
		return nil, fail("unsupported", "The observer did not complete the device probe.").WithStep(nextstep.Update("a newer kit has the pinned device net probe"))
	}
	httpOK := false
	if text := string(bytes.TrimSpace(fields["http_status"])); wholeNumber.MatchString(text) {
		var code int64
		_ = json.Unmarshal(fields["http_status"], &code)
		httpOK = code >= 200 && code < 300
	}
	matched := false
	var flag bool
	var number float64
	switch {
	case json.Unmarshal(fields["matched"], &flag) == nil && flag:
		matched = true
	case json.Unmarshal(fields["matched"], &number) == nil && number == 1 && !strings.HasPrefix(string(bytes.TrimSpace(fields["matched"])), "\""):
		matched = true
	}
	errorCode := bytes.TrimSpace(fields["error_code"])
	noError := len(errorCode) == 0 || string(errorCode) == "null"
	responseOK := httpOK && (contains == nil || matched) && noError
	out := newObject()
	out.set("ok", responseOK)
	if c.Device == "" {
		out.set("device", nil)
	} else {
		out.set("device", string(c.Device))
	}
	out.set("origin", target)
	out.set("origin_source", "explicit")
	out.set("method", method)
	out.set("trust", "device-default")
	for _, key := range []string{"dns", "tcp", "tls", "http_status", "body_bytes", "truncated", "error_domain", "error_code"} {
		out.set(key, compact(fields[key]))
	}
	check := newObject()
	check.set("ok", responseOK)
	check.set("http_2xx", httpOK)
	if contains != nil {
		check.set("contains_matched", matched)
	} else {
		check.set("contains_matched", nil)
	}
	out.set("response_check", check)
	if !responseOK {
		out.set("error", "tool-failed").set("message", "Device request or response check failed.")
	}
	return out, nil
}

// compact is a device's JSON value as it was sent, without the white space; a value that is missing is null.
func compact(raw json.RawMessage) json.RawMessage {
	var out bytes.Buffer
	if len(bytes.TrimSpace(raw)) == 0 || json.Compact(&out, raw) != nil {
		return json.RawMessage("null")
	}
	return out.Bytes()
}

// netLines is frostline_human.r_net: the request, the three stages, the response check and the network error.
func netLines(o *object) []string {
	text := func(key string) string {
		var s string
		_ = json.Unmarshal(o.values[key], &s)
		return s
	}
	status := "unavailable"
	var code int64
	if json.Unmarshal(o.values["http_status"], &code) == nil && code != 0 {
		status = strconv.FormatInt(code, 10)
	}
	lines := []string{"  " + text("method") + " " + text("origin") + " · HTTP " + status}
	for _, stage := range []string{"dns", "tcp", "tls"} {
		var state struct {
			State string `json:"state"`
		}
		name := "unknown"
		if json.Unmarshal(o.values[stage], &state) == nil && state.State != "" {
			name = state.State
		}
		lines = append(lines, "  "+strings.ToUpper(stage)+"  "+name)
	}
	check := "failed"
	if string(o.values["ok"]) == "true" {
		check = "passed"
	}
	lines = append(lines, "  Response check  "+check)
	if raw := bytes.TrimSpace(o.values["error_code"]); len(raw) != 0 && string(raw) != "null" {
		lines = append(lines, "  Network error  "+text("error_domain")+" "+string(raw))
	}
	return lines
}

// openURLLine is frostline_human.render's line for a verb with no renderer of its own: the command and its first four plain fields.
func openURLLine(o *object) string {
	var parts []string
	for _, key := range o.keys {
		if key == "ok" || key == "cmd" || key == "ms" {
			continue
		}
		if len(parts) == 4 {
			break
		}
		raw := bytes.TrimSpace(o.values[key])
		if len(raw) != 0 && (raw[0] == '{' || raw[0] == '[') {
			continue
		}
		parts = append(parts, key+" "+pyText(raw))
	}
	if len(parts) == 0 {
		return "✓ device open-url"
	}
	return "✓ device open-url · " + strings.Join(parts, ", ")
}
