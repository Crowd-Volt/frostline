package observeverbs

import (
	"bytes"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode/utf16"
	"unicode/utf8"

	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device bluetooth set --peripherals JSON | on | off | clear | notify --peripheral NAME --characteristic UUID --value HEX |
// status`: the device's Bluetooth LE radio. A system job on the device (runtime/linux-bluetooth/bluetooth_sim.m, ported from
// x86Sim's host/bluetoothsim/bluetoothsim.m, GPL-3.0-or-later) serves the service CoreBluetooth's managers check in with, so an
// app's central manager scans, connects and reads the virtual peripherals set here. launchd starts it when an app first makes a
// manager: until then the radio waits in the device and the reply says no app has started Bluetooth.

const (
	bluetoothPeripheralsMax = 16       // the stand-in's PERIPHERALS_MAX
	bluetoothBodyMax        = 60 << 10 // the peripherals' JSON, compacted, inside one guest publish
	bluetoothNameMax        = 64       // UTF-16 units, as the stand-in counts a name
	bluetoothValueMax       = 512      // bytes of one value
	bluetoothWait           = 3 * time.Second
)

// bluetoothUUID is a characteristic's UUID as CoreBluetooth writes it: 16 or 32 bits in hex, or the 128-bit form.
var bluetoothUUID = regexp.MustCompile(`^(?:[0-9A-Fa-f]{4}|[0-9A-Fa-f]{8}|[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})$`)

// bluetoothName is a peripheral's name the stand-in takes: 1 to bluetoothNameMax UTF-16 units of valid UTF-8.
func bluetoothName(name string) bool {
	return name != "" && utf8.ValidString(name) && len(utf16.Encode([]rune(name))) <= bluetoothNameMax
}

// bluetoothPeripherals checks --peripherals as far as the reply can say what is wrong (a JSON array of at most
// bluetoothPeripheralsMax objects, each with a name) and returns it compacted; the stand-in checks the rest.
func bluetoothPeripherals(text string) ([]byte, string) {
	var list []json.RawMessage
	if err := json.Unmarshal([]byte(text), &list); err != nil || list == nil {
		return nil, "--peripherals is a JSON array of peripherals: " +
			`'[{"name": "Heart", "services": [{"uuid": "180D", "characteristics": [{"uuid": "2A37", "value": "0048"}]}]}]'`
	}
	if len(list) > bluetoothPeripheralsMax {
		return nil, "--peripherals takes at most " + strconv.Itoa(bluetoothPeripheralsMax) + " peripherals"
	}
	for i, raw := range list {
		var p struct {
			Name *string `json:"name"`
		}
		if json.Unmarshal(raw, &p) != nil || bytes.TrimSpace(raw)[0] != '{' || p.Name == nil || !bluetoothName(*p.Name) {
			return nil, "--peripherals: peripheral " + strconv.Itoa(i+1) + " is not an object with a \"name\" of 1-" +
				strconv.Itoa(bluetoothNameMax) + " characters"
		}
	}
	var compact bytes.Buffer
	if err := json.Compact(&compact, []byte(text)); err != nil || compact.Len() > bluetoothBodyMax {
		return nil, "--peripherals is over " + strconv.Itoa(bluetoothBodyMax>>10) + " KiB"
	}
	return compact.Bytes(), ""
}

func (v *Verbs) bluetooth(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device bluetooth")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceBluetoothArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device bluetooth arguments")), nil
	}
	usage := func(message string) service.Reply {
		return r.failed(fail("usage", message).WithStep(nextstep.Help("device bluetooth")))
	}
	text := func(s *string) string {
		if s == nil {
			return ""
		}
		return *s
	}
	change := text(args.Change)
	peripheral, characteristic, value := text(args.Peripheral), strings.ToUpper(text(args.Characteristic)), strings.ToUpper(text(args.Value))
	notifyArgs := args.Peripheral != nil || args.Characteristic != nil || args.Value != nil
	var body []byte
	switch change {
	case "set":
		if notifyArgs {
			return usage("device bluetooth set takes --peripherals only"), nil
		}
		if args.Peripherals == nil {
			return usage("device bluetooth set takes --peripherals JSON (the peripherals apps find; [] for none)"), nil
		}
		peripherals, why := bluetoothPeripherals(*args.Peripherals)
		if why != "" {
			return usage(why), nil
		}
		body = peripherals
	case "notify":
		if args.Peripherals != nil {
			return usage("device bluetooth notify takes --peripheral, --characteristic and --value, not --peripherals"), nil
		}
		raw, err := hex.DecodeString(value)
		switch {
		case !bluetoothName(peripheral):
			return usage("device bluetooth notify takes --peripheral NAME, a peripheral's name (or identifier) set before"), nil
		case !bluetoothUUID.MatchString(characteristic):
			return usage("--characteristic is a UUID: 2A37, or the 128-bit form"), nil
		case err != nil || len(raw) == 0 || len(raw) > bluetoothValueMax:
			return usage("--value is the new value in hex, 1 to " + strconv.Itoa(bluetoothValueMax) + " bytes: --value 0050"), nil
		}
		body = []byte(hex.EncodeToString([]byte(peripheral)) + " " + characteristic + " " + value)
	case "on", "off", "clear", "status":
		if notifyArgs || args.Peripherals != nil {
			return usage("device bluetooth " + change + " takes no options"), nil
		}
	default:
		return usage("device bluetooth takes set, on, off, clear, notify or status first: " +
			`device bluetooth set --peripherals '[{"name": "Heart"}]'`), nil
	}
	device, refused, ok := v.openedURL(ctx, c, r, "device bluetooth")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	session := device.Session()
	if exited, record := device.AppExited(ctx); exited {
		return r.failed(urlAppGone(&session, record)), nil
	}
	state, err := device.Bluetooth(ctx, change, body, bluetoothWait)
	if err != nil {
		return r.failed(bluetoothFailure(ctx, err)), nil
	}
	if failure := bluetoothOutcome(change, &state); failure != nil {
		return r.failed(failure), nil
	}
	if err := device.Check(ctx); err != nil {
		return r.failed(readFailure(err)), nil
	}
	out := newObject().set("ok", true).set("change", change).set("answered", state.Answered)
	if !state.Answered {
		if change == "status" {
			return r.finish(r.way(out, nextstep.Words("no app has started Bluetooth on the device yet: the radio's state shows "+
				"once one makes a CBCentralManager"))), nil
		}
		return r.finish(r.way(out, nextstep.Frostline("device", "bluetooth", "status").Hint("no app has started Bluetooth on the device yet; the "+
			"radio is kept in the device, and an app that makes a CBCentralManager finds it: ask for its status then"))), nil
	}
	app := newObject().set("peripherals", state.Peripherals).set("managers", state.Clients).set("scanning", state.Scanning).
		set("connected", state.Connected).set("subscribed", state.Subscribed).set("discovered", state.Discovered).
		set("reads", state.Reads).set("writes", state.Writes).set("notifies", state.Notifies)
	out.set("outcome", state.Outcome).set("radio", state.Radio).set("app", app)
	return r.finish(out), nil
}

// bluetoothOutcome judges the stand-in's answer: nil when the request took (or no stand-in runs yet, except for a notification,
// which only a running stand-in can send).
func bluetoothOutcome(change string, state *ports.BluetoothState) *service.Failure {
	switch {
	case !state.Answered && change == "notify":
		return fail("device-failed", "No app has started Bluetooth on the device, so no app is subscribed to the value.").
			WithStep(nextstep.Frostline("device", "bluetooth", "status").Hint("ask again once an app makes a CBCentralManager"))
	case !state.Answered, change == "status", state.Outcome == "done":
		return nil
	case state.Outcome == "bad-peripheral":
		return fail("usage", "The device's Bluetooth radio refused a peripheral: each needs a name, services and characteristics "+
			"a \"uuid\", values hex or {\"text\": ...} of at most "+strconv.Itoa(bluetoothValueMax)+" bytes, no two with one "+
			"identifier.").WithStep(nextstep.Help("device bluetooth"))
	case state.Outcome == "no-peripheral":
		return fail("not-found", "The radio has no peripheral of that name or identifier.").
			WithStep(nextstep.Help("device bluetooth").Hint("`device bluetooth set` gives the radio its peripherals"))
	case state.Outcome == "no-characteristic":
		return fail("not-found", "That peripheral has no characteristic of that UUID.").
			WithStep(nextstep.Help("device bluetooth").Hint("`device bluetooth set` gives the radio its peripherals"))
	default:
		return fail("device-failed", "The device's Bluetooth radio did not take the request (outcome "+
			strconv.Quote(state.Outcome)+").")
	}
}

// bluetoothFailure judges a request that could not be made, as locationFailure does.
func bluetoothFailure(ctx context.Context, err error) *service.Failure {
	if ctx.Err() != nil {
		return fail("timeout", "The request was cut off before the device's Bluetooth radio answered; it may already be set.").
			WithStep(nextstep.Frostline("device", "bluetooth", "status"))
	}
	var read *ports.ReadError
	if errors.As(err, &read) && read.Kind == ports.ReadFailed && read.Cause != nil {
		return fail("device-failed", "The Bluetooth request could not be written in the device's frames folder: "+
			read.Cause.Error()+".")
	}
	return readFailure(err)
}
