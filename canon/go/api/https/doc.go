// Package https carries wire frames between a remote front and a member's serve over HTTP/2 with TLS 1.3.
//
// Design: inbox/go-core/DESIGN-w2-serve.md (rev 2) §1, §2 and §6. The routes are fixed:
//
//   - POST /v2/call: one call per HTTP/2 stream, full duplex. The request body carries client frames (call, stdin,
//     stdin_eof, cancel) in the api/wire framing; the response body carries server frames. An artifact frame is followed
//     by exactly its size in chunk frames. Resetting the stream cancels the call.
//   - HEAD and PUT /v2/blob/{sha256}: resumable, content-addressed uploads of a call's input descriptors.
//
// The server forces origin serve and the token's device scope onto every call before it reaches the core, attaches
// committed blobs as the call's descriptors, and refuses a client binary the box's kit does not pin before it reads a
// byte of the request. The client pins the server's public key; there is no certificate authority.
//
// Each call id is used once per token: serve remembers a token's call ids for 15 minutes and refuses a repeat as duplicate
// (409) before the core is dialled, so a call frame the client resends after a refused or reset stream never runs twice.
// A call refused before its frame was sent to the core (scope, policy, a slot's blob, the core unreachable) ran nowhere,
// so its id is forgotten and the same call may be sent again.
//
// A refusal carries its kind in the Frostline-Error header (a HEAD answer has no body); a successful blob answer is always
// 200 with Frostline-Blob, Frostline-Offset and Frostline-Size. Every stream is bounded: the call frame, a PUT body, each
// write to the client or the core, and each read of an artifact descriptor have deadlines, so a stalled peer cannot hold a
// request slot. Inline artifacts are at most 4 MiB; larger outputs move to GET /v2/out in S3.
package https
