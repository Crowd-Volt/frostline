#ifndef FROSTLINE_KEYBOARD_ARBITER_FRAME_H
#define FROSTLINE_KEYBOARD_ARBITER_FRAME_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

/*
 * What DisplayHost's keyboard arbiter (keyboard_arbiter.m) does with one message that reaches its NSXPC connection.
 *
 * The default runtime's UIKit speaks plain NSXPC to com.apple.UIKit.KeyboardManagement.hosted. iOS 27.2's UIKit (24B8117) reaches the
 * arbiter through BoardServices' BSNSXPCTransport (MEASURED, lab 6, 2026-12-19): the first message is {"bsxpc": "activate"},
 * then {"bsxpc": "connect", ...}, and every NSXPC message after that comes wrapped as
 * {"BSNSXPCMessage": {f, root, ool, replysig, proxynum, sequence}, "bsxpc_CID": uint64, "bsxpc_CIDr": bool}, some with a fourth
 * outer key "BSNSXPCReplyIsInternal": bool (MEASURED on the same connection after the first call).
 * A plain NSXPCListener cannot decode "activate" and invalidates the connection; UIKit's -[_UIRemoteKeyboards
 * queue_failedConnection:] then resigns the focused text field, so nothing can be typed.
 *
 * fl_kb_frame_route decides, per message:
 *   PLAIN    no BoardServices key: forward the message exactly as received (same event, same flags). This is the only
 *            outcome for the default runtime's messages, and a connection that started plain stays plain.
 *   CONTROL  "activate" (first message), then "connect" (second): consumed, nothing is invoked.
 *   WRAPPED  after "connect": forward the inner message with the inner "f" as the flags; the outer event's reply is kept.
 *   REFUSE   anything else: the caller invalidates the connection (fail closed). Malformed, out of order, unknown control,
 *            mixed plain and framed, unknown outer key, nested framing, a missing or wrongly typed "f" or "root", an inner
 *            message with too many keys, or a "root" over FL_KB_FRAME_ROOT_MAX bytes.
 *
 * The caller fills fl_kb_frame_in from the xpc dictionary (types only, plus the control string, the counts and root's
 * length); this header never touches the message itself, so it is tested on the host.
 */

enum { FL_KB_T_NONE = 0, FL_KB_T_STRING, FL_KB_T_DICT, FL_KB_T_UINT64, FL_KB_T_BOOL, FL_KB_T_DATA, FL_KB_T_OTHER };
enum { FL_KB_FRAME_PLAIN = 0, FL_KB_FRAME_CONTROL, FL_KB_FRAME_WRAPPED, FL_KB_FRAME_REFUSE };
/* a connection's framing state: fl_kb_frame_route moves it; a new connection starts at FL_KB_STATE_NEW */
enum { FL_KB_STATE_NEW = 0, FL_KB_STATE_PLAIN, FL_KB_STATE_ACTIVATED, FL_KB_STATE_CONNECTED };

#define FL_KB_FRAME_ROOT_MAX (1u << 20)   /* an arbiter call's archived arguments: MEASURED 59-641 bytes on 27.2 */
#define FL_KB_FRAME_INNER_KEYS_MAX 8      /* MEASURED 3-6 inner keys on 27.2 */
#define FL_KB_FRAME_CONTROL_KEYS_MAX 8    /* MEASURED 1 ("activate") and 4 ("connect") keys */

/* The outer keys fl_kb_frame_read (keyboard_arbiter.m) looks up, by these names only; the host test pins each one. */
#define FL_KB_KEY_CONTROL "bsxpc"
#define FL_KB_KEY_WRAPPED "BSNSXPCMessage"
#define FL_KB_KEY_CID "bsxpc_CID"
#define FL_KB_KEY_CIDR "bsxpc_CIDr"
#define FL_KB_KEY_INTERNAL "BSNSXPCReplyIsInternal"
/* and the inner keys of a wrapped message */
#define FL_KB_KEY_INNER_F "f"
#define FL_KB_KEY_INNER_ROOT "root"

/* Writes at most max bytes of s into buf (cap bytes, always NUL-terminated when cap > 0). Every byte outside printable ASCII,
 * and the backslash, is written as \xNN, so a guest-chosen name (an xpc key, a bundle id) can never start a new log line or
 * fake one. Stops before a byte that does not fit whole. Returns the length written. */
static inline size_t fl_kb_escape(char *buf, size_t cap, const char *s, size_t max) {
    static const char hex[] = "0123456789abcdef";
    size_t o = 0;
    if (!cap) return 0;
    for (size_t i = 0; s && i < max && s[i]; i++) {
        unsigned char c = (unsigned char)s[i];
        int plain = c >= 0x20 && c < 0x7f && c != '\\';
        if (o + (plain ? 1u : 4u) >= cap) break;
        if (plain) { buf[o++] = (char)c; continue; }
        buf[o++] = '\\'; buf[o++] = 'x'; buf[o++] = hex[c >> 4]; buf[o++] = hex[c & 15];
    }
    buf[o] = 0;
    return o;
}

typedef struct fl_kb_frame_in {
    int bsxpc;               /* type of the outer "bsxpc" */
    const char *control;     /* its value when it is a string, else NULL */
    int wrapped;             /* type of the outer "BSNSXPCMessage" */
    int cid, cidr;           /* types of the outer "bsxpc_CID" and "bsxpc_CIDr" */
    int internal;            /* type of the outer "BSNSXPCReplyIsInternal" */
    size_t outer_keys;       /* every outer key, counted */
    int inner_f, inner_root; /* types of the inner "f" and "root" (when "BSNSXPCMessage" is a dictionary) */
    int inner_framing;       /* the inner message itself carries "bsxpc" or "BSNSXPCMessage" */
    size_t inner_keys;       /* every inner key, counted */
    size_t root_len;         /* length of the inner "root" when it is data */
    uint64_t inner_flags;    /* the inner "f" when it is a uint64 */
} fl_kb_frame_in;

/* Returns the outcome; on PLAIN and WRAPPED, *ev_out and *flags_out are what the caller hands to NSXPC's decode. On CONTROL
 * and REFUSE they are NULL and 0. *why names the reason (static string). */
static inline int fl_kb_frame_route(const fl_kb_frame_in *in, int *state, const void *outer, const void *inner, uint64_t flags,
                                    const void **ev_out, uint64_t *flags_out, const char **why) {
    *ev_out = NULL;
    *flags_out = 0;
    *why = "ok";
    if (!in || !state) { *why = "no input"; return FL_KB_FRAME_REFUSE; }
    if (in->bsxpc == FL_KB_T_NONE && in->wrapped == FL_KB_T_NONE) {
        if (*state != FL_KB_STATE_NEW && *state != FL_KB_STATE_PLAIN) { *why = "plain message on a framed connection"; return FL_KB_FRAME_REFUSE; }
        *state = FL_KB_STATE_PLAIN;
        *ev_out = outer;
        *flags_out = flags;
        return FL_KB_FRAME_PLAIN;
    }
    if (in->bsxpc != FL_KB_T_NONE && in->wrapped != FL_KB_T_NONE) { *why = "control and wrapped message in one"; return FL_KB_FRAME_REFUSE; }
    if (in->bsxpc != FL_KB_T_NONE) {
        if (in->bsxpc != FL_KB_T_STRING || !in->control) { *why = "control is not a string"; return FL_KB_FRAME_REFUSE; }
        if (in->outer_keys > FL_KB_FRAME_CONTROL_KEYS_MAX) { *why = "control message has too many keys"; return FL_KB_FRAME_REFUSE; }
        if (!strcmp(in->control, "activate")) {
            if (*state != FL_KB_STATE_NEW) { *why = "activate out of order"; return FL_KB_FRAME_REFUSE; }
            *state = FL_KB_STATE_ACTIVATED;
            return FL_KB_FRAME_CONTROL;
        }
        if (!strcmp(in->control, "connect")) {
            if (*state != FL_KB_STATE_ACTIVATED) { *why = "connect out of order"; return FL_KB_FRAME_REFUSE; }
            *state = FL_KB_STATE_CONNECTED;
            return FL_KB_FRAME_CONTROL;
        }
        *why = "unknown control";
        return FL_KB_FRAME_REFUSE;
    }
    if (in->wrapped != FL_KB_T_DICT) { *why = "wrapped message is not a dictionary"; return FL_KB_FRAME_REFUSE; }
    if (*state != FL_KB_STATE_CONNECTED) { *why = "wrapped message before connect"; return FL_KB_FRAME_REFUSE; }
    if (in->cid != FL_KB_T_NONE && in->cid != FL_KB_T_UINT64) { *why = "bsxpc_CID is not a uint64"; return FL_KB_FRAME_REFUSE; }
    if (in->cidr != FL_KB_T_NONE && in->cidr != FL_KB_T_BOOL) { *why = "bsxpc_CIDr is not a bool"; return FL_KB_FRAME_REFUSE; }
    if (in->internal != FL_KB_T_NONE && in->internal != FL_KB_T_BOOL) { *why = "BSNSXPCReplyIsInternal is not a bool"; return FL_KB_FRAME_REFUSE; }
    if (in->outer_keys != 1u + (in->cid != FL_KB_T_NONE) + (in->cidr != FL_KB_T_NONE) + (in->internal != FL_KB_T_NONE)) { *why = "unknown outer key"; return FL_KB_FRAME_REFUSE; }
    if (in->inner_framing) { *why = "nested framing"; return FL_KB_FRAME_REFUSE; }
    if (in->inner_keys > FL_KB_FRAME_INNER_KEYS_MAX) { *why = "inner message has too many keys"; return FL_KB_FRAME_REFUSE; }
    if (in->inner_f != FL_KB_T_UINT64) { *why = "inner f missing or not a uint64"; return FL_KB_FRAME_REFUSE; }
    if (in->inner_root != FL_KB_T_DATA) { *why = "inner root missing or not data"; return FL_KB_FRAME_REFUSE; }
    if (in->root_len > FL_KB_FRAME_ROOT_MAX) { *why = "inner root over the size limit"; return FL_KB_FRAME_REFUSE; }
    if (!inner) { *why = "no inner message"; return FL_KB_FRAME_REFUSE; }
    *ev_out = inner;
    *flags_out = in->inner_flags;
    return FL_KB_FRAME_WRAPPED;
}

#endif
