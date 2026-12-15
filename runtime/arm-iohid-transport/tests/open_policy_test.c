/* iohid_open_policy.h: every decision the owned HID transport takes about a second (reader) client.
 * Plain C, host cc; prints PASS and exits 0 only when every check held. */
#include "../iohid_open_policy.h"
#include <stdio.h>
#include <string.h>

static int failures;
#define CHECK(cond, what) do { if(!(cond)){ fprintf(stderr, "FAIL %s (line %d)\n", what, __LINE__);failures++; } } while(0)

static const uint32_t APP[8] = {0, 0, 0, 0, 0, 63800, 0, 8};      /* the leased app process */
static const uint32_t OTHER[8] = {0, 0, 0, 0, 0, 63801, 0, 8};    /* another process: one word differs */
static const uint32_t OTHER_LAST[8] = {0, 0, 0, 0, 0, 63800, 0, 9};

static enum cv_iohid_open_role decide(int retired, int live, const uint32_t *opener, int primary, unsigned type,
                                      unsigned readers, const char **why, int *exclusive) {
 struct cv_iohid_open_facts f = {retired, live, APP, opener, primary, type, readers};
 return cv_iohid_open_decide(&f, why, exclusive);
}

int main(void) {
 const char *why;int exclusive;
 /* UIKit's client (type 2) is the primary, once. */
 CHECK(decide(0, 1, APP, 0, 2, 0, &why, &exclusive) == CV_IOHID_OPEN_PRIMARY && !why, "first type-2 open is the primary");
 /* (b) a second type-2 client is refused as before: the primary keeps exclusive delivery, readers or not. */
 for(unsigned r = 0; r <= CV_IOHID_READERS_MAX; r++) {
  CHECK(decide(0, 1, APP, 1, 2, r, &why, &exclusive) == CV_IOHID_OPEN_REFUSE && why && !strcmp(why, "already-open") &&
        exclusive, "second type-2 open refused, exclusive");
 }
 /* GameController's client (type 1, measured) in the same leased process is a reader, before or after the primary. */
 CHECK(decide(0, 1, APP, 1, 1, 0, &why, &exclusive) == CV_IOHID_OPEN_READER, "type 1, same process: reader");
 CHECK(decide(0, 1, APP, 0, 1, 3, &why, &exclusive) == CV_IOHID_OPEN_READER, "reader before the primary");
 CHECK(decide(0, 1, APP, 1, 1, CV_IOHID_READERS_MAX, &why, &exclusive) == CV_IOHID_OPEN_REFUSE &&
       !strcmp(why, "readers-full") && exclusive, "readers capped");
 /* Only the measured type: admin (0) and the rest are refused. */
 for(unsigned type = 0; type < 64; type++) {
  if(type == 1 || type == 2)continue;
  CHECK(decide(0, 1, APP, 1, type, 0, &why, &exclusive) == CV_IOHID_OPEN_REFUSE && !strcmp(why, "open-client-type"),
        "other client types refused");
 }
 /* (a) another process (any audit word but the leased app's) is refused for every type, primary or reader. */
 for(unsigned type = 0; type <= 4; type++) {
  for(int primary = 0; primary <= 1; primary++) {
   CHECK(decide(0, 1, OTHER, primary, type, 0, &why, &exclusive) == CV_IOHID_OPEN_REFUSE && !strcmp(why, "audit-differs"),
         "another process refused");
   CHECK(decide(0, 1, OTHER_LAST, primary, type, 0, &why, &exclusive) == CV_IOHID_OPEN_REFUSE &&
         !strcmp(why, "audit-differs"), "another process refused (last word)");
  }
  CHECK(decide(0, 0, APP, 0, type, 0, &why, &exclusive) == CV_IOHID_OPEN_REFUSE && !strcmp(why, "no-live-lease"),
        "no lease refused");
  CHECK(decide(1, 1, APP, 0, type, 0, &why, &exclusive) == CV_IOHID_OPEN_REFUSE && !strcmp(why, "retired"),
        "retired refused");
 }
 /* Every reader message: open, same lease generation and audit as at its open, and sent by that audit. */
 CHECK(cv_iohid_reader_live(0, 1, 0, 7, APP, 7, APP, APP) == 0, "live reader message");
 CHECK(cv_iohid_reader_live(0, 1, 0, 7, APP, 7, APP, OTHER) == EACCES, "message from another process refused");
 CHECK(cv_iohid_reader_live(0, 1, 0, 7, APP, 7, APP, OTHER_LAST) == EACCES, "message from another process (last word)");
 CHECK(cv_iohid_reader_live(0, 1, 0, 8, APP, 7, APP, APP) == ESTALE, "new lease generation: stale");
 CHECK(cv_iohid_reader_live(0, 1, 0, 7, OTHER, 7, APP, APP) == ESTALE, "lease now another process: stale");
 CHECK(cv_iohid_reader_live(0, 1, 0, 0, APP, 0, APP, APP) == ESTALE, "no generation: stale");
 CHECK(cv_iohid_reader_live(0, 1, ENOENT, 7, APP, 7, APP, APP) == ENOENT, "lease read error");
 CHECK(cv_iohid_reader_live(0, 0, 0, 7, APP, 7, APP, APP) == ENOTCONN, "closed reader");
 CHECK(cv_iohid_reader_live(1, 1, 0, 7, APP, 7, APP, APP) == ECANCELED, "retired transport");
 /* A reader's queue never takes the primary's place; the primary is only reader -1. */
 CHECK(cv_iohid_is_primary(-1), "-1 is the primary");
 for(int r = 0; r < CV_IOHID_READERS_MAX; r++)CHECK(!cv_iohid_is_primary(r), "every reader slot is not the primary");
 /* Routing: a reader looks things up, keeps its own idle queue and may send 70002; everything else is refused. */
 unsigned allowed[] = {70001, 70003, 70006, 70011, 70012, 70014, 70015, 70016, 70017, 70024};
 for(unsigned i = 0; i < sizeof(allowed) / sizeof(*allowed); i++)
  for(int r = 0; r < CV_IOHID_READERS_MAX; r++)CHECK(cv_iohid_route_for(r, allowed[i]) == CV_IOHID_ROUTE_CONNECTION, "allowed");
 CHECK(cv_iohid_route_for(0, 70002) == CV_IOHID_ROUTE_READER_PROPERTIES, "70002 to its shape-checked handler");
 for(unsigned id = 0; id < 80000; id++) {
  int listed = id == 70002;
  for(unsigned i = 0; i < sizeof(allowed) / sizeof(*allowed); i++)listed |= allowed[i] == id;
  if(!listed)CHECK(cv_iohid_route_for(1, id) == CV_IOHID_ROUTE_REFUSE, "every other reader routine refused");
  CHECK(cv_iohid_route_for(-1, id) == CV_IOHID_ROUTE_CONNECTION, "the primary's routing is unchanged");
 }
 /* A reader sees the keyboard only. */
 CHECK(cv_iohid_matching_for(0, 3) == 2 && cv_iohid_matching_for(0, 1) == 0 && cv_iohid_matching_for(0, 2) == 2,
       "reader matching: keyboard only");
 CHECK(cv_iohid_matching_for(-1, 3) == 3 && cv_iohid_matching_for(-1, 1) == 1, "primary matching unchanged");
 CHECK(cv_iohid_service_visible(0, 1, 0) && !cv_iohid_service_visible(0, 0, 1) && !cv_iohid_service_visible(0, 0, 0),
       "reader: keyboard visible, digitizer not");
 CHECK(cv_iohid_service_visible(-1, 1, 0) && cv_iohid_service_visible(-1, 0, 1) && !cv_iohid_service_visible(-1, 0, 0),
       "primary sees both");
 /* 70002's shape: complex, one OOL descriptor (type 1 here) repeated by its count, 56 bytes, no reply right. */
 CHECK(cv_iohid_reader_properties_shape(1, 1, 56, 0, 1, 64, 64, 1), "the measured shape");
 CHECK(!cv_iohid_reader_properties_shape(0, 1, 56, 0, 1, 64, 64, 1), "not complex");
 CHECK(!cv_iohid_reader_properties_shape(1, 2, 56, 0, 1, 64, 64, 1), "two descriptors");
 CHECK(!cv_iohid_reader_properties_shape(1, 1, 60, 0, 1, 64, 64, 1), "wrong size");
 CHECK(!cv_iohid_reader_properties_shape(1, 1, 56, 1, 1, 64, 64, 1), "with a reply right");
 CHECK(!cv_iohid_reader_properties_shape(1, 1, 56, 0, 0, 64, 64, 1), "not an OOL descriptor");
 CHECK(!cv_iohid_reader_properties_shape(1, 1, 56, 0, 1, 64, 65, 1), "size and count differ");
 if(failures){fprintf(stderr, "%d failures\n", failures);return 1;}
 printf("PASS\n");
 return 0;
}
