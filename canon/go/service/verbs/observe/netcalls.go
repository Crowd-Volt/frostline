package observeverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/domain/model"
	"frostline/domain/netcalls"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `net calls`, `net fake` and `net clear`: the HTTP calls of the app that is up, and answers in its server's place. The observer that
// the runtime loads into every app notes and answers them inside the app (runtime/linux-ui-observer/net_calls.m), so an app needs
// no change, no proxy and no certificate. Nobody asked: nothing is noted. The core writes the fakes into the device's folder, where
// they hold over a relaunch; fakes asked for before `up` wait on the host for it. A repeated `net fake` (Converges) adds the same fake
// once more, which changes no answer.

const (
	netAskWait   = 10 * time.Second
	netRowsShown = 50       // calls of one answer, without --last
	netTextShown = 24 << 10 // bytes of one body in an answer: a script takes a reply of 64 KiB, with both bodies
	netURLShown  = 500      // of an address in the list; one call in full has it whole
	netShowMax   = 32       // names of --show
	netAddresses = 5        // addresses named beside the first fake that nobody met
)

// netPhone is the device of one call: up (device), or down with its fakes waiting on the host (device nil).
type netPhone struct {
	device ports.URLDevice
	v      *Verbs
	id     model.DeviceID
	ended  bool // the app is gone, the device's folder is there
	joined bool // fakes that waited on the host came into the device's file just now: the app has not read them
}

// NetBooks are the fakes that wait for a device's start, and the order of the calls that read or write any: one `net fake`, `net calls`
// or `net clear` of a device at a time, since each reads the fakes' file and writes it again.
type NetBooks struct {
	ports.NetWaiting

	alone sync.Map // device to *sync.Mutex
}

// WaitingFakes keeps them in rows.
func WaitingFakes(rows ports.NetWaiting) *NetBooks { return &NetBooks{NetWaiting: rows} }

// turn waits until no other call reads or writes the fakes of the call's device; what it returns lets the next one go.
func (b *NetBooks) turn(c *service.Request) func() {
	if b == nil {
		return func() {}
	}
	held, _ := b.alone.LoadOrStore(string(c.Device), &sync.Mutex{})
	mu := held.(*sync.Mutex) //nolint:forcetypeassert,errcheck // the map holds nothing else
	mu.Lock()
	return mu.Unlock
}

func (p *netPhone) close() {
	if p.device != nil {
		p.device.Close()
	}
}

// netOpen opens the device of a call; one with no app up is no failure.
func (v *Verbs) netOpen(ctx context.Context, c *service.Request, r *run, verb string) (*netPhone, *service.Failure) {
	if err := c.Commit(); err != nil {
		return nil, fail("permission", verb+" authorization changed")
	}
	if v.Waiting == nil {
		return nil, fail("unsupported", "This core keeps no record of an app's calls.")
	}
	phone := &netPhone{v: v, id: model.DeviceID(c.Device)}
	device, err := v.URL(ctx, phone.id)
	if err != nil || device == nil {
		var read *ports.ReadError
		if errors.As(err, &read) && read != nil && read.Kind == ports.ReadNoSession {
			return phone, nil
		}
		return nil, readFailure(err)
	}
	if device.Session().UnderTest { // the test's runner would answer, and the app under test would never meet the fake
		device.Close()
		return nil, fail("unsupported", "A UI test runs on this device: the app it tests takes neither net calls nor net fake. Start the app with frostline up for them.").
			WithStep(nextstep.Help(verb))
	}
	phone.device = device
	phone.ended, _ = device.AppExited(ctx)
	r.scale = device.TimeScale()
	return phone, nil
}

// book reads the fakes in force. Those that waited for this device's start and were not taken by it join them.
func (p *netPhone) book(ctx context.Context) (netcalls.Book, error) {
	waiting, err := p.v.Waiting.Read(ctx, p.id)
	if err != nil {
		return netcalls.Book{}, err //nolint:wrapcheck // the host's own words
	}
	if p.device == nil {
		return netcalls.ReadBook(waiting), nil
	}
	raw, err := p.device.NetBook(ctx)
	if err != nil {
		return netcalls.Book{}, err //nolint:wrapcheck // a ports.ReadError
	}
	book := netcalls.ReadBook(raw)
	if waiting != nil {
		late := netcalls.ReadBook(waiting)
		for i := range late.Fakes {
			if _, err := book.Add(&late.Fakes[i]); err != nil {
				return book, err
			}
		}
		if err := p.save(ctx, &book); err != nil {
			return book, err
		}
		p.joined = true
		return book, p.v.Waiting.Write(ctx, p.id, nil) //nolint:wrapcheck // the host's own words
	}
	return book, nil
}

func (p *netPhone) save(ctx context.Context, book *netcalls.Book) error {
	if p.device != nil {
		return p.device.SetNetBook(ctx, book.Encode()) //nolint:wrapcheck // a ports.ReadError
	}
	if len(book.Fakes) == 0 {
		return p.v.Waiting.Write(ctx, p.id, nil) //nolint:wrapcheck // the host's own words
	}
	return p.v.Waiting.Write(ctx, p.id, book.Encode()) //nolint:wrapcheck // the host's own words
}

// ask sends one command to the app's observer.
func (p *netPhone) ask(ctx context.Context, verb, argument string) (*netcalls.Seen, *service.Failure) {
	reply, err := p.device.Ask(ctx, verb, argument, netAskWait, true) // forget: calls and bodies do not stay in the device's folder
	if err != nil {
		return nil, readFailure(err)
	}
	var seen netcalls.Seen
	if json.Unmarshal(reply, &seen) != nil || seen.Status != "ok" {
		return nil, fail("unsupported", "The app's observer does not know its calls.").WithStep(oldKitNext)
	}
	return &seen, nil
}

// met is how many calls met each fake.
func (p *netPhone) met(ctx context.Context) func(n int) int64 {
	var hits []uint32
	if p.device != nil {
		hits, _ = p.device.NetHits(ctx)
	}
	return func(n int) int64 {
		if n < 0 || n >= len(hits) {
			return 0
		}
		return int64(hits[n])
	}
}

func hostFailure(err error) *service.Failure {
	var read *ports.ReadError
	if errors.As(err, &read) {
		return readFailure(err)
	}
	return fail("device-failed", "the device's fakes could not be kept: "+err.Error())
}

// fakeRows are the fakes for an answer, and a sentence for each that no call met; what the app asked instead is said once.
func fakeRows(fakes []netcalls.Fake, met func(int) int64, seen *netcalls.Seen) (rows []*object, unmet []string) {
	rows, unmet = []*object{}, []string{}
	veil := netcalls.NewVeil(nil)
	for i := range fakes {
		fake := &fakes[i]
		rows = append(rows, newObject().set("id", fake.N).set("for", veil.Text(fake.Names())).set("gives", fake.Gives()).set("met", met(fake.N)))
		if met(fake.N) != 0 {
			continue
		}
		line := fmt.Sprintf("no call met fake %d (%s)", fake.N, veil.Text(fake.Names()))
		if seen != nil && len(unmet) == 0 {
			switch asked := seen.Asked(veil, netAddresses); {
			case len(asked) != 0:
				line += "; the app asked " + strings.Join(asked, ", ")
			case seen.FromStart:
				line += "; the app has made no call since its start"
			default:
				line += "; the app has made no call since the record began"
			}
		}
		unmet = append(unmet, line)
	}
	return rows, unmet
}

// netFake puts an answer, a failure or a delay in the place of a server's.
func (v *Verbs) netFake(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "net fake")
	args, ok := service.TypedArguments(c.Args).(*schema.NetFakeArgs)
	if !ok {
		return r.failed(fail("usage", "invalid net fake arguments")), nil
	}
	fake, err := fakeOf(args, c.InputFile)
	if err != nil {
		return r.failed(fail("usage", "net fake: "+err.Error()).WithStep(nextstep.Help("net fake"))), nil
	}
	defer v.Waiting.turn(c)()
	phone, refused := v.netOpen(ctx, c, r, "net fake")
	if refused != nil {
		return r.failed(refused), nil
	}
	defer phone.close()
	book, err := phone.book(ctx)
	if err != nil {
		return r.failed(hostFailure(err)), nil
	}
	n, err := book.Add(fake)
	if err != nil {
		return r.failed(fail("usage", "net fake: "+err.Error()).WithStep(nextstep.Frostline("net", "clear"))), nil
	}
	if err = phone.save(ctx, &book); err != nil {
		return r.failed(hostFailure(err)), nil
	}
	out := newObject().set("ok", true).set("id", n).set("for", netcalls.NewVeil(nil).Text(fake.Names())).set("gives", fake.Gives())
	if phone.device == nil {
		return r.finish(r.way(out.set("in_force", "from the app's first call after up"), nextstep.Frostline("up").Hint("the app meets the fake from its first call"))), nil
	}
	if phone.ended {
		return r.finish(r.way(out.set("in_force", "from the app's next start"), relaunch)), nil
	}
	seen, refused := phone.ask(ctx, "net-load", "")
	if refused != nil {
		return r.failed(refused), nil
	}
	if !seen.CanFake() {
		return r.failed(fail("unsupported", "This iOS runtime's networking is not the one the fakes were built for, so the app would not meet one.").WithStep(oldKitNext)), nil
	}
	if slices.Contains(seen.Refused, n) { // Go's patterns and Apple's differ in a few forms: the app holds no such fake, so neither does the file
		book.Clear(n)
		book.Off = false // the question itself began the record
		if err = phone.save(ctx, &book); err != nil {
			return r.failed(hostFailure(err)), nil
		}
		return r.failed(fail("usage", "net fake: iOS does not take the pattern "+netcalls.NewVeil(nil).Text(fake.Names())+", so no call would meet it. A named group is (?<name>...).").
			WithStep(nextstep.Help("net fake"))), nil
	}
	out.set("in_force", "now")
	if fake.Status == http204 && len(fake.Body) != 0 {
		out.set("note", "a 204 has no body: an app may not read the one given")
	}
	return r.finish(r.way(out, nextstep.Frostline("relaunch").
		Hint("the app meets the fake at its next call; what it already loaded stays on screen until it asks again, which a relaunch makes it do"))), nil
}

const http204 = 204

// fakeOf reads the arguments, from the one object of --fake-json or from the options.
func fakeOf(args *schema.NetFakeArgs, file *os.File) (*netcalls.Fake, error) {
	ask := &netcalls.Ask{}
	if args.FakeJson != nil {
		if args.Url != nil || args.Status != nil || args.Body != nil || args.Fail != nil || args.Delay != nil || args.Times != nil || args.Method != nil || len(args.Header) != 0 {
			return nil, errors.New("--fake-json holds the whole fake: give no other option but --file")
		}
		var err error
		if ask, err = netcalls.AskOf([]byte(*args.FakeJson)); err != nil {
			return nil, err //nolint:wrapcheck // a sentence for the caller
		}
	} else if err := askOfOptions(ask, args); err != nil {
		return nil, err
	}
	if args.File != nil {
		if ask.HasBody {
			return nil, errors.New("give the body once: in the call, or as a file")
		}
		if file == nil {
			return nil, errors.New("the file was not sent with the call")
		}
		body, err := io.ReadAll(io.LimitReader(file, netcalls.BodyMax+1))
		if err != nil {
			return nil, errors.New("the file could not be read")
		}
		ask.Body, ask.HasBody = body, true
	}
	return ask.Fake() //nolint:wrapcheck // a sentence for the caller
}

func askOfOptions(ask *netcalls.Ask, args *schema.NetFakeArgs) error {
	ask.URL, ask.Method, ask.Fail = said(args.Url), said(args.Method), said(args.Fail)
	if args.Status != nil {
		if ask.Status = int(*args.Status); ask.Status == 0 {
			ask.Status = -1
		}
	}
	if args.Times != nil {
		if ask.Times = int(*args.Times); ask.Times == 0 {
			ask.Times = -1
		}
	}
	if args.Body != nil {
		ask.Body, ask.HasBody = []byte(*args.Body), true
	}
	if args.Delay != nil {
		seconds, err := netcalls.SecondsOf(*args.Delay)
		if err != nil {
			return err //nolint:wrapcheck // a sentence for the caller
		}
		ask.Delay = seconds
	}
	for _, line := range args.Header {
		name, value, found := strings.Cut(line, ":")
		if !found {
			return errors.New("--header takes 'Name: value'")
		}
		if ask.Headers == nil {
			ask.Headers = map[string]string{}
		}
		ask.Headers[strings.TrimSpace(name)] = strings.TrimSpace(value)
	}
	return nil
}

func said(p *string) string {
	if p == nil {
		return ""
	}
	return *p
}

// netClear takes fakes back. With the last one gone the app's next start is as if nobody had asked.
func (v *Verbs) netClear(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "net clear")
	args, ok := service.TypedArguments(c.Args).(*schema.NetClearArgs)
	if !ok {
		return r.failed(fail("usage", "invalid net clear arguments")), nil
	}
	n := 0
	if args.Id != nil {
		var err error
		if n, err = strconv.Atoi(strings.TrimPrefix(*args.Id, "#")); err != nil || n < 1 {
			return r.failed(fail("usage", "net clear takes the number of a fake, or none for all").WithStep(nextstep.Help("net clear"))), nil
		}
	}
	defer v.Waiting.turn(c)()
	phone, refused := v.netOpen(ctx, c, r, "net clear")
	if refused != nil {
		return r.failed(refused), nil
	}
	defer phone.close()
	book, err := phone.book(ctx)
	if err != nil {
		return r.failed(hostFailure(err)), nil
	}
	gone := book.Clear(n)
	if n != 0 && len(gone) == 0 {
		return r.failed(fail("not-found", fmt.Sprintf("this device has no fake %d", n)).WithStep(nextstep.Frostline("net", "calls").Hint("it lists the fakes"))), nil
	}
	if len(gone) == 0 && phone.device != nil {
		if raw, readErr := phone.device.NetBook(ctx); readErr == nil && raw == nil { // nobody ever asked here: nothing to write, and the app stays as it is
			return r.finish(newObject().set("ok", true).set("cleared", []any{}).set("left", 0)), nil
		}
	}
	if err = phone.save(ctx, &book); err != nil {
		return r.failed(hostFailure(err)), nil
	}
	var seen *netcalls.Seen
	if phone.device != nil && !phone.ended {
		if seen, refused = phone.ask(ctx, "net-load", ""); refused != nil {
			return r.failed(refused), nil
		}
		if len(gone) != 0 {
			seen, _ = phone.ask(ctx, "net-calls", "")
		}
	}
	rows, unmet := fakeRows(gone, phone.met(ctx), seen)
	out := newObject().set("ok", true).set("cleared", rows).set("left", len(book.Fakes))
	if len(unmet) != 0 {
		out.set("unmet", unmet)
	}
	return r.finish(out), nil
}

// netCalls lists the app's calls, or shows one in full.
func (v *Verbs) netCalls(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "net calls")
	args, ok := service.TypedArguments(c.Args).(*schema.NetCallsArgs)
	if !ok {
		return r.failed(fail("usage", "invalid net calls arguments")), nil
	}
	usage := func(message string) service.Reply {
		return r.failed(fail("usage", message).WithStep(nextstep.Help("net calls")))
	}
	var n, leg int64
	if args.Id != nil {
		if n, leg, ok = netcalls.ParseID(*args.Id); !ok {
			return usage("net calls takes the id of a call (7, or 7.1 for its redirect); the part of an address goes behind --url"), nil
		}
	}
	if len(args.Show) > netShowMax {
		return usage("--show takes at most " + strconv.Itoa(netShowMax) + " names"), nil
	}
	last := int64(netRowsShown)
	if args.Last != nil {
		if last = *args.Last; last < 1 || last > 500 {
			return usage("--last is 1 to 500"), nil
		}
	}
	filter := &netcalls.Fake{}
	if args.Url != nil {
		found, err := (&netcalls.Ask{URL: *args.Url, Status: 200}).Fake()
		if err != nil {
			return usage("--url: " + err.Error()), nil
		}
		filter = found
	}
	defer v.Waiting.turn(c)()
	phone, refused := v.netOpen(ctx, c, r, "net calls")
	if refused != nil {
		return r.failed(refused), nil
	}
	defer phone.close()
	switch {
	case phone.device == nil:
		if f := v.noneOpen(ctx, c, &ports.ReadError{Kind: ports.ReadNoSession}); f != nil {
			return r.failed(f), nil
		}
		return r.failed(readFailure(&ports.ReadError{Kind: ports.ReadNoSession})), nil
	case phone.ended:
		_, record := phone.device.AppExited(ctx)
		session := phone.device.Session()
		return r.failed(urlAppGone(&session, record)), nil
	}
	book, err := phone.book(ctx)
	if err != nil {
		return r.failed(hostFailure(err)), nil
	}
	if raw, readErr := phone.device.NetBook(ctx); readErr == nil && (raw == nil || book.Off) { // the app's next start notes from its first call
		book.Off = false
		if err = phone.save(ctx, &book); err != nil {
			return r.failed(hostFailure(err)), nil
		}
	}
	if phone.joined {
		if _, refused = phone.ask(ctx, "net-load", ""); refused != nil {
			return r.failed(refused), nil
		}
	}
	veil := netcalls.NewVeil(args.Show)
	if n != 0 {
		one, wrong := phone.ask(ctx, "net-call", fmt.Sprintf("%d %d", n, leg))
		if wrong != nil {
			return r.failed(wrong), nil
		}
		if one.Call == nil {
			return r.failed(fail("not-found", "the record holds no call "+*args.Id+" (it keeps the last 500 of this start)").
				WithStep(nextstep.Frostline("net", "calls").Hint("it lists the calls"))), nil
		}
		return r.finish(fullCall(one.Call, veil)), nil
	}
	seen, refused := phone.ask(ctx, "net-calls", "")
	if refused != nil {
		return r.failed(refused), nil
	}
	failedOnly := args.Failed != nil && *args.Failed
	rows := []*object{}
	for i := range seen.Calls {
		call := &seen.Calls[i]
		if (failedOnly && !call.Failed()) || !filter.Meets(call.Method, call.URL) {
			continue
		}
		rows = append(rows, callRow(call, veil, netURLShown))
	}
	out := newObject().set("ok", true)
	total := len(rows)
	if over := total - int(last); over > 0 {
		rows = slices.Delete(rows, 0, over)
	}
	out.set("calls", rows).set("total", total)
	switch since := time.UnixMilli(int64(seen.Since * 1000)).UTC().Format("15:04:05Z"); {
	case seen.FromStart:
		out.set("record", "from the app's start")
	case seen.Began:
		out.set("record", "begins now: what the app asked before is not known")
	default:
		out.set("record", "since "+since)
	}
	fakes, unmet := fakeRows(book.Fakes, phone.met(ctx), seen)
	if len(fakes) != 0 {
		out.set("fakes", fakes)
	}
	if len(unmet) != 0 {
		out.set("unmet", unmet)
	}
	if not := seen.NotSeen(veil); len(not) != 0 {
		out.set("not_seen", not)
	}
	if len(rows) == 0 && !seen.FromStart {
		r.way(out, nextstep.Frostline("relaunch").Hint("the record then holds the app's calls from the first"))
	}
	return r.finish(out), nil
}

// callRow is a call in the list.
func callRow(call *netcalls.Call, veil *netcalls.Veil, most int) *object {
	address := veil.Text(call.URL)
	if len(address) > most {
		address = strings.ToValidUTF8(address[:most], "") + "..."
	}
	row := newObject().set("id", call.ID()).set("method", veil.Text(call.Method)).set("url", address)
	if call.Status != 0 {
		row.set("status", call.Status)
	}
	if ms, done := call.MS(); done {
		row.set("ms", ms)
	} else {
		row.set("running", true)
	}
	row.set("size", max(call.Size, 0)).set("failed", call.Failed())
	if call.Error != nil {
		row.set("error", call.Error.Line(veil))
	}
	if call.Fake > 0 {
		row.set("fake", call.Fake)
	}
	if call.Cache {
		row.set("cache", true)
	}
	return row
}

// fullCall is one call with its headers and bodies.
func fullCall(call *netcalls.Full, veil *netcalls.Veil) *object {
	row := callRow(&call.Call, veil, 8<<10)
	row.set("sent_headers", veil.Headers(call.Asked))
	bodyRow(row, "sent", call.Sent, call.Asked, call.SentCut, veil)
	if (call.SentStream || call.SentSize > 0) && len(call.Sent) == 0 && !call.BodiesDropped {
		row.set("sent_note", "the app sent a stream: its bytes are not kept") // the size is known at the end of the call
	}
	if call.Got != nil {
		row.set("headers", veil.Headers(call.Got))
	}
	bodyRow(row, "body", call.Body, call.Got, call.BodyCut, veil)
	if call.BodiesDropped {
		row.set("body_note", "the bodies are gone: newer calls took their room")
	}
	out := newObject().set("ok", true).set("call", row)
	if names := veil.Names(); len(names) != 0 {
		out.set("hidden", names)
	}
	return out
}

func bodyRow(row *object, name string, body []byte, headers map[string]string, cut bool, veil *netcalls.Veil) {
	shown, why := veil.Body(body, headers, cut)
	switch {
	case why != "":
		row.set(name+"_note", "not shown: "+why)
	case len(shown) > netTextShown:
		row.set(name, strings.ToValidUTF8(shown[:netTextShown], "")).set(name+"_note", fmt.Sprintf("the first %d of %d bytes", netTextShown, len(shown)))
	case len(body) != 0:
		row.set(name, shown)
	}
}

// netHuman is the answer of the three verbs for a person.
func netHuman(verb string, reply *object) string {
	var a struct {
		For     string    `json:"for"`
		Gives   string    `json:"gives"`
		InForce string    `json:"in_force"`
		Note    string    `json:"note"`
		Record  string    `json:"record"`
		Calls   []netRow  `json:"calls"`
		Fakes   []fakeRow `json:"fakes"`
		Cleared []fakeRow `json:"cleared"`
		Unmet   []string  `json:"unmet"`
		NotSeen []string  `json:"not_seen"`
		Hidden  []string  `json:"hidden"`
		Call    struct {
			SentHeaders map[string]string `json:"sent_headers"`
			Headers     map[string]string `json:"headers"`
			Sent        string            `json:"sent"`
			SentNote    string            `json:"sent_note"`
			Body        string            `json:"body"`
			BodyNote    string            `json:"body_note"`
			netRow
		} `json:"call"`
		ID       int    `json:"id"`
		Total    int    `json:"total"`
		Out      string `json:"out"`
		Recorded int    `json:"recorded"`
		Skipped  int    `json:"skipped"`
		Bytes    int    `json:"bytes"`
		Loaded   int    `json:"loaded"`
		Match    string `json:"match"`
		Strict   bool   `json:"strict"`
	}
	_ = json.Unmarshal(encode(reply), &a)
	lines := []string{}
	fakes := func(rows []fakeRow, did string) {
		for _, f := range rows {
			lines = append(lines, fmt.Sprintf("%sfake %d: %s -> %s; met %d time(s)", did, f.ID, f.For, f.Gives, f.Met))
		}
	}
	switch {
	case verb == "net fake":
		lines = append(lines, fmt.Sprintf("✓ fake %d, %s: %s -> %s", a.ID, a.InForce, a.For, a.Gives))
		if a.Note != "" {
			lines = append(lines, a.Note)
		}
	case verb == "net record":
		line := fmt.Sprintf("✓ recorded %d call(s) (%d bytes, match=%s) to %s", a.Recorded, a.Bytes, a.Match, a.Out)
		if a.Skipped > 0 {
			line += fmt.Sprintf(" (%d skipped)", a.Skipped)
		}
		lines = append(lines, line)
	case verb == "net replay":
		mode := "passthrough"
		if a.Strict {
			mode = "strict offline"
		}
		lines = append(lines, fmt.Sprintf("✓ replaying %d call(s) (%s, match=%s), %s", a.Loaded, mode, a.Match, a.InForce))
	case verb == "net clear":
		if len(a.Cleared) == 0 {
			lines = append(lines, "✓ no fake to clear")
		}
		fakes(a.Cleared, "✓ cleared ")
	case reply.has("call"):
		call := &a.Call
		lines = append(lines, "✓ "+call.line())
		side := func(mark string, headers map[string]string, body, note string) {
			names := []string{}
			for name := range headers {
				names = append(names, name)
			}
			slices.Sort(names)
			for _, name := range names {
				lines = append(lines, mark+" "+name+": "+headers[name])
			}
			if body != "" {
				lines = append(lines, "", body)
			}
			if note != "" {
				lines = append(lines, "("+note+")")
			}
		}
		side(">", call.SentHeaders, call.Sent, call.SentNote)
		side("<", call.Headers, call.Body, call.BodyNote)
		if len(a.Hidden) != 0 {
			lines = append(lines, "hidden: "+strings.Join(a.Hidden, ", ")+" (--show NAME shows one)")
		}
	default:
		lines = append(lines, fmt.Sprintf("✓ %d call(s); the record: %s", a.Total, a.Record))
		for i := range a.Calls {
			lines = append(lines, a.Calls[i].line())
		}
		fakes(a.Fakes, "")
	}
	lines = append(append(lines, a.Unmet...), a.NotSeen...)
	return strings.Join(append(lines, ways(reply)...), "\n")
}

type fakeRow struct {
	For   string `json:"for"`
	Gives string `json:"gives"`
	ID    int    `json:"id"`
	Met   int64  `json:"met"`
}

type netRow struct {
	MS      *float64 `json:"ms"`
	ID      string   `json:"id"`
	Method  string   `json:"method"`
	URL     string   `json:"url"`
	Error   string   `json:"error"`
	Status  int64    `json:"status"`
	Size    int64    `json:"size"`
	Fake    int64    `json:"fake"`
	Running bool     `json:"running"`
	Cache   bool     `json:"cache"`
}

func (n *netRow) line() string {
	parts := []string{n.ID, n.Method, n.URL}
	switch {
	case n.Error != "":
		parts = append(parts, "failed: "+n.Error)
	case n.Status != 0:
		parts = append(parts, strconv.FormatInt(n.Status, 10))
	}
	if n.Running {
		parts = append(parts, "still running")
	} else if n.MS != nil {
		parts = append(parts, strconv.FormatFloat(*n.MS, 'f', -1, 64)+" ms", strconv.FormatInt(n.Size, 10)+" bytes")
	}
	if n.Fake != 0 {
		parts = append(parts, "(fake "+strconv.FormatInt(n.Fake, 10)+")")
	}
	if n.Cache {
		parts = append(parts, "(from the app's cache)")
	}
	return strings.Join(parts, "  ")
}
