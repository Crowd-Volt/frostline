package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"strconv"
	"strings"

	"frostline/api/wire"
	"frostline/service"
)

// blobHandler serves the internal member verb _blob on the caller's own store (design W2-serve §2 rev 2.1):
//
//	_blob stat SHA                        → {"state","offset","size"}
//	_blob put SHA --size N --offset O     the request's bytes on stdin (at most 8 MiB) → the durable state
//	_blob get SHA                         the committed blob as a read-only artifact descriptor
//	_blob need MANIFEST                   → {"missing":[i...]}: file entries whose blobs the store lacks (rev 2.5)
//	_blob assemble MANIFEST               → {"sha","size"}: the manifest's tree as a new committed tar blob
//
// Serve runs it as the member, so the store is always the peer's own: no argument names an owner.
func blobHandler(store *blobStore) service.Handler {
	return func(ctx context.Context, c *service.Request) (service.Reply, error) {
		req, err := parseBlobArgs(c.Args.Argv())
		if err != nil {
			return blobRefusal(err), nil
		}
		uid := c.Principal.UID
		switch req.action {
		case "stat":
			st, statErr := store.stat(ctx, uid, req.digest)
			if statErr != nil {
				return blobRefusal(statErr), nil
			}
			return blobResult(st), nil
		case "put":
			stdin := c.Stdin
			if stdin == nil {
				stdin = strings.NewReader("")
			}
			in := newStallReader(ctx, stdin, store.stall) // a dropped or silent upload releases the partial's lock
			defer func() { _ = in.Close() }()
			st, putErr := store.put(ctx, c.Principal.Account, uid, req.digest, req.size, req.offset, in)
			if putErr != nil {
				return blobRefusal(putErr), nil
			}
			return blobResult(st), nil
		case "need":
			missing, needErr := store.need(ctx, uid, req.digest)
			if needErr != nil {
				return blobRefusal(needErr), nil
			}
			body, _ := json.Marshal(struct { //nolint:errchkjson // integers always encode
				Missing []int `json:"missing"`
			}{missing})
			return service.Reply{Code: 0, Started: true, Result: body}, nil
		case "assemble":
			out, size, asmErr := store.assemble(ctx, c.Principal.Account, uid, req.digest)
			if asmErr != nil {
				return blobRefusal(asmErr), nil
			}
			body, _ := json.Marshal(struct { //nolint:errchkjson // strings and integers always encode
				SHA  string `json:"sha"`
				Size int64  `json:"size"`
			}{out.String(), size})
			return service.Reply{Code: 0, Started: true, Result: body}, nil
		default: // get
			f, openErr := store.open(uid, req.digest)
			if openErr != nil {
				return blobRefusal(openErr), nil
			}
			defer func() { _ = f.Close() }()
			info, statErr := f.Stat()
			if statErr != nil || c.Artifact == nil {
				return blobRefusal(errBlobStore), nil
			}
			if sendErr := c.Artifact(wire.Artifact{Name: "blob", Kind: wire.ArtifactFile, Size: info.Size(), Mode: 0o400}, f); sendErr != nil {
				return service.Reply{Code: 20, Started: true, Err: &wire.Error{Code: wire.CodeDeviceFailure,
					Message: "the blob could not be sent", Effect: wire.EffectNone}}, nil
			}
			return service.Reply{Code: 0, Started: true}, nil
		}
	}
}

type blobRequest struct {
	action string
	digest blobDigest
	size   int64
	offset int64
}

// parseBlobArgs reads ACTION SHA [--size N --offset O]; put requires both numbers and the other actions refuse them.
func parseBlobArgs(argv []string) (blobRequest, error) {
	var req blobRequest
	var rest []string
	flags := map[string]int64{}
	for i := 0; i < len(argv); i++ {
		a := argv[i]
		name, value, inline := strings.Cut(a, "=")
		if name != "--size" && name != "--offset" {
			rest = append(rest, a)
			continue
		}
		if !inline {
			if i+1 >= len(argv) {
				return req, errBlobInput
			}
			i++
			value = argv[i]
		}
		n, err := strconv.ParseInt(value, 10, 64)
		if _, dup := flags[name]; dup || err != nil || n < 0 || strconv.FormatInt(n, 10) != value {
			return req, errBlobInput
		}
		flags[name] = n
	}
	if len(rest) != 2 {
		return req, errBlobInput
	}
	req.action = rest[0]
	d, err := parseBlobDigest(rest[1])
	if err != nil {
		return req, err
	}
	req.digest = d
	size, hasSize := flags["--size"]
	offset, hasOffset := flags["--offset"]
	switch req.action {
	case "put":
		if !hasSize || !hasOffset {
			return req, errBlobInput
		}
		req.size, req.offset = size, offset
	case "stat", "get", "need", "assemble":
		if len(flags) != 0 {
			return req, errBlobInput
		}
	default:
		return req, errBlobInput
	}
	return req, nil
}

func blobResult(st blobState) service.Reply {
	body, _ := json.Marshal(struct { //nolint:errchkjson // strings and integers always encode
		State  string `json:"state"`
		Offset int64  `json:"offset"`
		Size   int64  `json:"size"`
	}{st.state(), st.Offset, st.Size})
	return service.Reply{Code: 0, Started: true, Result: body}
}

// blobRefusal maps a store error to a typed refusal. Data.blob names the kind serve turns into its HTTP refusal.
func blobRefusal(err error) service.Reply {
	kind, code, message, effect := "", wire.CodeUsage, err.Error(), wire.EffectNone
	var written writtenError
	if errors.As(err, &written) {
		effect = wire.EffectUnknown // the request changed the store before the refusal
	}
	switch {
	case errors.Is(err, errBlobMissing):
		kind = string(wire.BlobMissing)
	case errors.Is(err, errBlobMismatch):
		kind = string(wire.BlobMismatch)
	case errors.Is(err, errBlobRange):
		kind = string(wire.BlobRange)
	case errors.Is(err, errBlobBusy):
		kind, code = string(wire.BlobRange), wire.CodeBusy // another upload holds it: re-read the state and continue
	case errors.Is(err, errBlobInput), errors.Is(err, errBlobTooLarge):
		kind = string(wire.BlobInput)
	case errors.Is(err, errArchiveSpace):
		kind, code = string(wire.BlobSpace), wire.CodeDenied
	case errors.Is(err, io.ErrUnexpectedEOF), errors.Is(err, context.Canceled), errors.Is(err, context.DeadlineExceeded),
		errors.Is(err, errBlobStall):
		kind, code, effect = string(wire.BlobInterrupted), wire.CodeDeadline, wire.EffectUnknown // a durable prefix may remain
	default:
		kind, code, message, effect = string(wire.BlobStore), wire.CodeDeviceFailure, "the blob store failed", wire.EffectUnknown
	}
	data, _ := json.Marshal(map[string]string{"blob": kind}) //nolint:errchkjson // a map of strings always encodes
	return service.Reply{Code: exitForBlob(code), Started: true,
		Err: &wire.Error{Code: code, Message: message, Effect: effect, Data: data}}
}

func exitForBlob(c wire.Code) int {
	switch c {
	case wire.CodeBusy:
		return 4
	case wire.CodeDeadline:
		return 5
	case wire.CodeNoSession:
		return 3
	case wire.CodeDeviceFailure, wire.CodeOutcomeUnknown:
		return 20
	case wire.CodeUsage, wire.CodeDenied, wire.CodeStaleSession, wire.CodeEvidenceUnavailable, wire.CodeServiceRestarting:
		return 2
	}
	return 2
}
