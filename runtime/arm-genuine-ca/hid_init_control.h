/* Owned control pipe data only, not Apple wire or a service capability. */
#ifndef CV_HID_INIT_CONTROL_H
#define CV_HID_INIT_CONTROL_H
#include <stdint.h>
#include <string.h>
#define CV_HID_INIT_CONTROL_NAME "dev.frostline.frostline.hid-init.CONTROL"
enum { CV_HID_INIT_MAX_REQUESTS=128, CV_HID_INIT_MAX_LEASES=8 };
struct cv_hid_init_lease { uint32_t audit[8];uint64_t generation;uint32_t sequence,live; };
static inline int cv_hid_init_lease_matches(const struct cv_hid_init_lease *r,const uint32_t actual[8],uint64_t generation,uint32_t sequence) {
 return r->live==1 && r->generation && (!generation || r->generation==generation) &&
 r->sequence==sequence && !memcmp(r->audit,actual,8*sizeof(uint32_t));
}
/* No services are registered in this dedicated namespace. An otherwise
 * supported lookup cannot return success/null. Preserve real error45/124;
 * convert only an unbound success policy into actual service-not-found124. */
static inline int cv_hid_init_absent_error(int existing_error) {return existing_error?existing_error:124;}
#endif
