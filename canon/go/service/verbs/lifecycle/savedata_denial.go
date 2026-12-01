package lifecycleverbs

import (
	"context"
	"fmt"

	"frostline/service/authz"
)

// deviceDenial is frostline_users.device_check for what authz leaves to the live state: a device nobody owns that a session runs
// (started before accounts) belongs to the admins.
func (r *Reads) deviceDenial(ctx context.Context, verb string, w who, device string, force, runOwnerOnly bool) (what, next string, denied bool, err error) {
	if !w.Team || w.Account == "" {
		return "", "", false, nil
	}
	if runOwnerOnly { // a Code Mode run reaches only a device its member owns, whatever --force says (run_owner_refusal)
		return r.runDenial(ctx, w, device)
	}
	if w.Admin && force {
		return "", "", false, nil
	}
	owners, err := r.Owners(ctx)
	if err != nil {
		return "", "", false, fmt.Errorf("device owners: %w", err)
	}
	if owners[device] != "" || device == "" {
		return "", "", false, nil // owned: authz decided it
	}
	key := device
	sessions, err := r.load(ctx)
	if err != nil {
		return "", "", false, err
	}
	for _, s := range sessions {
		if s.key != key || terminal(str(s.doc, "state")) || !s.alive {
			continue
		}
		what = fmt.Sprintf("device %s (started before multi-user mode, so it belongs to the admins) is not yours: %s needs its owner", device, verb)
		if w.Admin {
			return what + " (or --force)", "frostline " + verb + " --force   (you are an admin: act on it anyway)", true, nil
		}
		return what + " or an admin with --force", fmt.Sprintf("frostline %s   (on your own device, %s; frostline devices shows who owns what)", verb,
			authz.DefaultDevice(w.Account, r.Facts)), true, nil
	}
	return "", "", false, nil
}

// runDenial is frostline_core.run_owner_refusal for push-file: the owner is the live session's own (its run's owner), else the one
// registered for the device; a device nobody owns and nothing runs on is free to the member (authz decided they may start it).
func (r *Reads) runDenial(ctx context.Context, w who, device string) (what, next string, denied bool, err error) {
	const denial = "a code-mode run reaches only a device its member owns"
	if device == "" || device == "auto" {
		return denial, "frostline devices", true, nil
	}
	book, err := r.owners(ctx, w)
	if err != nil {
		return "", "", false, fmt.Errorf("device owners: %w", err)
	}
	sessions, err := r.load(ctx)
	if err != nil {
		return "", "", false, err
	}
	for _, s := range sessions {
		if s.key == device && !terminal(str(s.doc, "state")) && s.alive {
			if book.of(s) == w.Account {
				return "", "", false, nil
			}
			return denial, "frostline devices", true, nil
		}
	}
	if owner := book.device[device]; owner == w.Account || owner == "" {
		return "", "", false, nil
	}
	return denial, "frostline devices", true, nil
}
