/* Who may open the owned com.apple.iohideventsystem transport, and what a reader may do.
 *
 * UIKit's event client (type 2, passive) is the primary: the one connection with an event queue, exclusive as before.
 * GameController opens its own client in the same app process to find a hardware keyboard (GCKeyboard): without it
 * GCKeyboard stays nil, and apps that show keyboard focus only when one is attached never do (lab 8 .39, G1-Glide:
 * 4 refused opens; an app without GameController: none). That client is type 1 (monitor, measured on the lab 8
 * overlay) and is admitted as a reader: the same leased app process only (its exact audit token, checked again on every
 * message), at most CV_IOHID_READERS_MAX, the keyboard service only. It makes and starts a queue: a reader gets its own
 * idle queue, which no event ever reaches (publish writes the primary's ring only), so delivery stays the primary's.
 *
 * Every decision the transport takes about a reader is one of these functions, so the host tests (tests/open_policy_test.c)
 * cover the code the transport runs. Pure C with no Apple header: audit tokens are their eight 32-bit words. */
#ifndef CV_IOHID_OPEN_POLICY_H
#define CV_IOHID_OPEN_POLICY_H

#include <errno.h>
#include <stdint.h>

enum { CV_IOHID_PRIMARY_CLIENT_TYPE = 2, CV_IOHID_READER_CLIENT_TYPE = 1, CV_IOHID_READERS_MAX = 4,
       CV_IOHID_AUDIT_WORDS = 8, CV_IOHID_KEYBOARD_ONLY = 2 };
enum cv_iohid_open_role { CV_IOHID_OPEN_REFUSE = 0, CV_IOHID_OPEN_PRIMARY = 1, CV_IOHID_OPEN_READER = 2 };
enum cv_iohid_route { CV_IOHID_ROUTE_REFUSE = 0, CV_IOHID_ROUTE_CONNECTION = 1, CV_IOHID_ROUTE_READER_PROPERTIES = 2 };

static inline int cv_iohid_same_audit(const uint32_t *a, const uint32_t *b) {
 for(int i = 0; i < CV_IOHID_AUDIT_WORDS; i++)if(a[i] != b[i])return 0;
 return 1;
}

struct cv_iohid_open_facts {
 int retired;                /* the transport is retired */
 int lease_live;             /* the device's app lease was read and has a generation */
 const uint32_t *lease;      /* the leased app process's audit words (when lease_live) */
 const uint32_t *opener;     /* the open message's kernel audit words */
 int primary_open;           /* the primary connection is open */
 unsigned client_type;       /* IOHIDEventSystemClient type from the open */
 unsigned readers;           /* reader connections open now */
};

/* The role for one open; *why names a refusal and *exclusive says it is the exclusive-access one. */
static inline enum cv_iohid_open_role cv_iohid_open_decide(const struct cv_iohid_open_facts *f, const char **why,
                                                           int *exclusive) {
 *why = 0;*exclusive = 0;
 if(f->retired){*why = "retired";return CV_IOHID_OPEN_REFUSE;}
 if(!f->lease_live){*why = "no-live-lease";return CV_IOHID_OPEN_REFUSE;}
 if(!cv_iohid_same_audit(f->lease, f->opener)){*why = "audit-differs";return CV_IOHID_OPEN_REFUSE;}
 if(f->client_type == CV_IOHID_PRIMARY_CLIENT_TYPE) {
  if(f->primary_open){*why = "already-open";*exclusive = 1;return CV_IOHID_OPEN_REFUSE;}
  return CV_IOHID_OPEN_PRIMARY;
 }
 if(f->client_type != CV_IOHID_READER_CLIENT_TYPE){*why = "open-client-type";return CV_IOHID_OPEN_REFUSE;}
 if(f->readers >= CV_IOHID_READERS_MAX){*why = "readers-full";*exclusive = 1;return CV_IOHID_OPEN_REFUSE;}
 return CV_IOHID_OPEN_READER;
}

/* A reader's message is live while the reader is open, the lease reads back as the same generation and the same audit
 * it opened under, and the message comes from that audit. 0, or why not (ESTALE retires the transport, as for the
 * primary). */
static inline int cv_iohid_reader_live(int retired, int open, int lease_error, uint64_t lease_generation,
                                       const uint32_t *lease, uint64_t reader_generation, const uint32_t *reader,
                                       const uint32_t *message) {
 if(retired)return ECANCELED;
 if(!open)return ENOTCONN;
 if(lease_error)return lease_error;
 if(!lease_generation || lease_generation != reader_generation || !cv_iohid_same_audit(lease, reader))return ESTALE;
 if(!cv_iohid_same_audit(message, reader))return EACCES;
 return 0;
}

/* The primary owns the transport's own queue fields; a reader's queue is always stored in its reader slot. */
static inline int cv_iohid_is_primary(int reader) { return reader < 0; }

/* Where a connection message goes. The primary: every routine to the connection handlers (which refuse what they do not
 * know). A reader: service lookups and properties, its own idle queue, and 70002 (a send-only plist it sends after its
 * lookups; shape-checked, recorded, never parsed or kept). Everything else from a reader is refused. */
static inline enum cv_iohid_route cv_iohid_route_for(int reader, unsigned id) {
 if(cv_iohid_is_primary(reader))return CV_IOHID_ROUTE_CONNECTION;
 switch(id) {
 case 70002: return CV_IOHID_ROUTE_READER_PROPERTIES;
 case 70001: /* copy_matching_services (the keyboard only) */
 case 70003: /* clear_service_cache */
 case 70006: /* service_conforms_to */
 case 70011: /* copy_property_for_service */
 case 70012: /* copy_properties_for_service */
 case 70014: /* copy_property */
 case 70015: /* queue_create: the reader's own idle queue */
 case 70016: /* queue_start */
 case 70017: /* queue_stop */
 case 70024: /* register_record_service_changed */
  return CV_IOHID_ROUTE_CONNECTION;
 default: return CV_IOHID_ROUTE_REFUSE;
 }
}

/* The service set a matching selects (1 digitizer, 2 keyboard, 3 both, 0 none), narrowed to the keyboard for a reader. */
static inline int cv_iohid_matching_for(int reader, int mask) {
 return cv_iohid_is_primary(reader) ? mask : (mask & CV_IOHID_KEYBOARD_ONLY);
}
/* A service a reader may see or classify: the keyboard only. The primary sees both. */
static inline int cv_iohid_service_visible(int reader, int is_keyboard, int is_digitizer) {
 return is_keyboard || (cv_iohid_is_primary(reader) && is_digitizer);
}

/* 70002's shape: complex, one out-of-line descriptor whose size the trailing count repeats, 56 bytes, no reply right. */
static inline int cv_iohid_reader_properties_shape(int complex, uint32_t descriptors, uint32_t size, int has_reply,
                                                   unsigned descriptor_type, uint32_t ool_size, uint32_t count,
                                                   unsigned ool_type) {
 return complex && descriptors == 1 && size == 56 && !has_reply && descriptor_type == ool_type && ool_size == count;
}

#endif
