package arbiter

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strconv"
	"strings"
	"time"
)

// The refusal classes of the arbiter (ARBITER.md) and of the namespace service it extends.
const (
	CodeNotMember    = "not-member"
	CodeSlots        = "slots"
	CodeExists       = "exists"
	CodeNoSuchMember = "no-such-member"
	CodeBadName      = "bad-name"
	CodeBadRequest   = "bad-request"
	CodeForward      = "forward"
	CodeMemberBusy   = "member-busy"
	CodeTeamBusy     = "team-busy"
	CodeNoTeam       = "no-team"
	CodeOneAccount   = "one-account" // the machine's disk can show the store to one account only
)

// ServeActive is the serve state of a member whose frostline-serve.service runs (`team.ls`: active, enabled or off).
const ServeActive = "active"

// Enroll actions of `team.enroll`.
const (
	EnrollMint   = "mint"
	EnrollRevoke = "revoke"
	// EveryInvite is the id that withdraws every unused invite of the member.
	EveryInvite = "all"
)

// Refusal is the service saying no: Code is its class, Message its one line for people, Kind the sub-reason of a `forward`
// refusal. Match it with errors.As, or IsCode.
type Refusal struct {
	Op      string
	Code    string
	Message string
	Kind    string
}

func (r *Refusal) Error() string { return r.Message }

// IsCode reports whether err is a refusal of class code.
func IsCode(err error, code string) bool {
	var refusal *Refusal
	return errors.As(err, &refusal) && refusal != nil && refusal.Code == code
}

// Client asks the service for the typed operations, one connection for each call.
type Client struct {
	Socket     string // "" is DefaultSocket
	RootSocket string // "" is DefaultRootSocket: where team.add, team.remove, team.set, team.enroll and team.sync are asked (root only)
}

// Call is one operation: connect, ask, read the reply, close the connection. The descriptors that rode with the reply are the
// caller's.
func (c *Client) Call(ctx context.Context, op string, fields Fields) (Reply, error) {
	conn, err := Dial(ctx, c.Socket)
	if err != nil {
		return Reply{}, err
	}
	defer func() { _ = conn.Close() }()
	return conn.Call(ctx, op, fields)
}

// RootCall is one of root's operations (team.add, team.remove, team.set, team.enroll, team.sync): it goes to the root socket, which only
// root can open. The shared socket refuses these whoever asks.
func (c *Client) RootCall(ctx context.Context, op string, fields Fields) (Reply, error) {
	path := c.RootSocket
	if path == "" {
		path = DefaultRootSocket
	}
	conn, err := Dial(ctx, path)
	if err != nil {
		return Reply{}, err
	}
	defer func() { _ = conn.Close() }()
	return conn.Call(ctx, op, fields)
}

func (c *Client) decodeRoot(ctx context.Context, op string, fields Fields, out any) error {
	reply, err := c.RootCall(ctx, op, fields)
	if err != nil {
		return err
	}
	defer reply.Close()
	return reply.decode(out)
}

func (c *Client) decode(ctx context.Context, op string, fields Fields, out any) error {
	reply, err := c.Call(ctx, op, fields)
	if err != nil {
		return err
	}
	defer reply.Close()
	return reply.decode(out)
}

// Member is a member as the arbiter reports it. Pin and Serve come with `team.add` (the member's serve key and state); Held and
// Serve with `team.ls`.
type Member struct {
	Name  string `json:"name,omitempty"`
	Pin   string `json:"pin,omitempty"`
	Serve string `json:"serve,omitempty"`
	// Replaced: the member that had this account's number before it. Its account is gone, so this `team add` took it off the team.
	Replaced string `json:"replaced,omitempty"`
	UID      int    `json:"uid"`
	Port     int    `json:"port"`
	Slots    int    `json:"slots"`
	Held     int    `json:"held,omitempty"`
	Admin    bool   `json:"admin"`
	// Joined: this `team add` put the account on the team (it was not on it).
	Joined bool `json:"joined,omitempty"`
}

// TeamShow is the answer to `team.show`: whether the box is a team box, and for a member who it is and what the box holds.
type TeamShow struct {
	Member   *Member `json:"member,omitempty"`
	Held     int     `json:"held"`
	BoxHeld  int     `json:"box_held"`
	BoxSlots int     `json:"box_slots"`
	Team     bool    `json:"team"`
}

// TeamShow asks who the caller is on the team (any account may ask).
func (c *Client) TeamShow(ctx context.Context) (TeamShow, error) {
	var out TeamShow
	err := c.decode(ctx, "team.show", nil, &out)
	return out, err
}

// SlotStatus is the answer to `slot.status`: whether a launch would get a slot now, and the counts.
type SlotStatus struct {
	// Pressure is the caller's slice as the kernel reports it (nil: a service that does not say, or no slice).
	Pressure *Pressure `json:"pressure,omitempty"`
	Code     string    `json:"code,omitempty"`
	Why      string    `json:"why,omitempty"`
	Held     int       `json:"held"`
	Slots    int       `json:"slots"`
	BoxHeld  int       `json:"box_held"`
	BoxSlots int       `json:"box_slots"`
	// MemoryDevices is the most devices a slot is given for in the caller's memory share, an upper bound for light apps (0: a service
	// that does not say).
	MemoryDevices int `json:"memory_devices,omitempty"`
	// Queued is how many launches wait in line on the box (`up --queue`; a count, no member named).
	Queued int  `json:"queued,omitempty"`
	Free   bool `json:"free"`
	// Queueable: the refusal is a cap or memory that a device's end can free, so `up --queue` may wait in line for it.
	Queueable bool `json:"queueable,omitempty"`
}

// Pressure is the slice's report: Warn is the one plain line the service words when the slice sat at its memory limit and stalled
// ("" when nothing is wrong).
type Pressure struct {
	Warn string `json:"warn"`
}

// SlotStatus asks whether the caller could start a device now.
func (c *Client) SlotStatus(ctx context.Context) (SlotStatus, error) {
	var out SlotStatus
	err := c.decode(ctx, "slot.status", nil, &out)
	return out, err
}

// Instant is a time the service reports as unix seconds (a number) or an RFC 3339 text.
type Instant struct{ time.Time }

// UnmarshalJSON reads either form.
func (i *Instant) UnmarshalJSON(data []byte) error {
	text := strings.TrimSpace(string(data))
	if text == "null" {
		return nil
	}
	if unquoted, err := strconv.Unquote(text); err == nil {
		if t, perr := time.Parse(time.RFC3339, unquoted); perr == nil {
			i.Time = t
			return nil
		}
		text = unquoted
	}
	seconds, err := strconv.ParseFloat(text, 64)
	if err != nil {
		return fmt.Errorf("arbiter: %q is not a time", text)
	}
	whole := int64(seconds)
	i.Time = time.Unix(whole, int64((seconds-float64(whole))*1e9)).UTC()
	return nil
}

// MarshalJSON writes the time as RFC 3339 text.
func (i Instant) MarshalJSON() ([]byte, error) {
	if i.IsZero() {
		return []byte("null"), nil
	}
	return json.Marshal(i.UTC().Format(time.RFC3339))
}

// Device is one running device as the service listed it. Device is what the supervisor reported: a label, not a proof.
type Device struct {
	Since  Instant `json:"since"`
	Member string  `json:"member"`
	Unit   string  `json:"unit"`
	Device string  `json:"device"`
	Kind   string  `json:"kind"`
	UID    int     `json:"uid"`
	PID    int     `json:"pid"`
}

// Devices lists the caller's own running devices, or, for an administrator or root with all, every member's.
func (c *Client) Devices(ctx context.Context, all bool) ([]Device, error) {
	var out struct {
		Devices []Device `json:"devices"`
	}
	err := c.decode(ctx, "devices.list", Fields{"all": Bool(all)}, &out)
	return out.Devices, err
}

// Listing is the answer to `team.ls`. LendingOff names the shared-memory bound that does not hold while the box lends no memory past
// a member's share ("" when it lends).
type Listing struct {
	LendingOff string   `json:"lending_off,omitempty"`
	Members    []Member `json:"members"`
	BoxSlots   int      `json:"box_slots"`
	BoxHeld    int      `json:"box_held"`
}

// TeamLs lists the members (root and administrators).
func (c *Client) TeamLs(ctx context.Context) (Listing, error) {
	var out Listing
	err := c.decode(ctx, "team.ls", nil, &out)
	return out, err
}

// TeamAdd makes name a member, or finds it when it already is (root; idempotent). The reply carries the member's serve key (Pin).
func (c *Client) TeamAdd(ctx context.Context, name string) (Member, error) {
	var out struct {
		Member Member `json:"member"`
	}
	err := c.decodeRoot(ctx, "team.add", Fields{"name": String(name)}, &out)
	if err == nil && out.Member.Name == "" {
		out.Member.Name = name
	}
	return out.Member, err
}

// Removed is the answer to `team.remove`.
type Removed struct {
	Removed string `json:"removed"`
	// Invites is what became of the account's unused invites: InvitesWithdrawn, or InvitesKept when its core did not run or did not answer.
	Invites string `json:"invites,omitempty"`
	// Problems are what could not be ended (a store view that stays mounted): the account is off the team all the same.
	Problems []string `json:"problems,omitempty"`
	Ended    struct {
		Devices int `json:"devices"`
		// Processes are all that the account ran, counted by the caller just before: the removal ends them too.
		Processes int `json:"processes"`
	} `json:"ended"`
}

// What became of the unused invites of an account that was taken off the team.
const (
	InvitesWithdrawn = "withdrawn"
	InvitesKept      = "kept"
)

// TeamRemove takes name off the team (root). It is refused with CodeMemberBusy while a device is up, unless force. Without wait it is
// refused with CodeTeamBusy while another team change holds the team lock (a team sync attaching store views); with wait it waits.
func (c *Client) TeamRemove(ctx context.Context, name string, force, wait bool) (Removed, error) {
	var out Removed
	err := c.decodeRoot(ctx, "team.remove", Fields{"name": String(name), "force": Bool(force), "wait": Bool(wait)}, &out)
	return out, err
}

// TeamSetMember changes a member's slot cap or admin flag (root); a nil field is left as it is.
func (c *Client) TeamSetMember(ctx context.Context, name string, slots *int, admin *bool) (Member, error) {
	fields := Fields{"name": String(name)}
	if slots != nil {
		fields["slots"] = Int(*slots)
	}
	if admin != nil {
		fields["admin"] = Bool(*admin)
	}
	reply, err := c.RootCall(ctx, "team.set", fields)
	if err != nil {
		return Member{}, err
	}
	defer reply.Close()
	// ARBITER.md says the reply is "the member": bare, or under "member".
	var out Member
	if inner, ok := reply.Fields["member"]; ok {
		err = decodeInto(inner, &out)
	} else {
		err = reply.decode(&out)
	}
	if err == nil && out.Name == "" {
		out.Name = name
	}
	return out, err
}

// Box is the answer to a box change: the slot cap now in force and, when the box just became a team box, what became of its /proc
// hiding (#2134: "hidden", "already" or "failed: WHY"; "" when the change made no team box).
type Box struct {
	Processes string `json:"processes"`
	Slots     int    `json:"box_slots"`
}

// TeamSetBox changes the box's slot cap (root). With first set, a personal box becomes a team box: team.json is made with that
// account as its first administrator (`team box --slots N --admin NAME`), and the box's /proc hides each member's processes from
// the others.
func (c *Client) TeamSetBox(ctx context.Context, boxSlots int, first string) (Box, error) {
	fields := Fields{"box_slots": Int(boxSlots)}
	if first != "" {
		fields["init"] = String(first)
	}
	var out Box
	err := c.decodeRoot(ctx, "team.set", fields, &out)
	return out, err
}

func decodeInto(raw json.RawMessage, out any) error {
	if err := json.Unmarshal(raw, out); err != nil {
		return fmt.Errorf("%w: %w", ErrProtocol, err)
	}
	return nil
}

// TeamEnroll runs the member's own `_enroll ACTION VALUE` as the member (root) and returns its JSON result. The reply's result is
// the JSON object itself, or JSON text that holds it; both come back as the object's bytes.
func (c *Client) TeamEnroll(ctx context.Context, name, action, value string) (json.RawMessage, error) {
	reply, err := c.RootCall(ctx, "team.enroll", Fields{"name": String(name), "action": String(action), "value": String(value)})
	if err != nil {
		return nil, err
	}
	defer reply.Close()
	result, ok := reply.Fields["result"]
	if !ok {
		return nil, fmt.Errorf("%w: team.enroll answered without a result", ErrProtocol)
	}
	var text string
	if json.Unmarshal(result, &text) == nil { // JSON text: the member's front printed it
		return json.RawMessage(text), nil
	}
	return result, nil
}
