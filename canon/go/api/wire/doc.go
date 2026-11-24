// Package wire is the frame protocol between the frostline front and the box service (frostline-core serve) on
// /run/frostline/core.sock, and the body of HTTPS /v2/call. SPEC.md is the normative description; this package is its
// only implementation. It holds no policy: peer authentication is api/local's, authorization is service/authz's.
package wire
