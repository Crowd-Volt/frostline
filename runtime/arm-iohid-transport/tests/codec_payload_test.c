/* Pure host data tests only; no IOKit symbols, event objects or callbacks. */
#include "../iohid_codec_payload.h"
#include <assert.h>
#include <limits.h>
#include <stdio.h>
int main(void) {
 unsigned char data[8]={0,0x11,0x22,0x33,0x44,0x55,0xfe,0xff},out[8],zero[8]={0};
 char hex[17];
 assert(!cv_codec_copy_payload(out,data,8));assert(!memcmp(out,data,8));
 int64_t bad[]={INT64_MIN,-1,0,1,7,9,UINT32_MAX,INT64_MAX};
 for(unsigned i=0;i<sizeof(bad)/sizeof(*bad);i++) {
  /* Invalid length must never dereference even this invalid pointer. */
  memset(out,0xa5,8);assert(cv_codec_copy_payload(out,(void *)(uintptr_t)1,bad[i])==CV_CODEC_BAD_LENGTH);
  assert(!memcmp(out,zero,8));
 }
 assert(cv_codec_copy_payload(out,NULL,8)==CV_CODEC_NULL_DATA);assert(!memcmp(out,zero,8));
 cv_codec_hex(hex,data);assert(!strcmp(hex,"001122334455feff"));
 assert(!cv_codec_parse_nonce(hex,out));assert(!memcmp(out,data,8));
 const char *badhex[]={"","001122334455fef","001122334455fefff","001122334455feFG","001122334455fe f","001122334455fe$f"};
 for(unsigned i=0;i<sizeof(badhex)/sizeof(*badhex);i++)assert(cv_codec_parse_nonce(badhex[i],out));
 assert(cv_codec_parse_nonce(NULL,out));
 puts("PASS: exact 8-byte copy, null/negative/oversize bounds, canonical nonce parsing");return 0;
}
