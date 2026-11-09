/* Pure host-testable bounds only. This never constructs or decodes IOHID bytes. */
#ifndef CV_IOHID_CODEC_PAYLOAD_H
#define CV_IOHID_CODEC_PAYLOAD_H
#include <stdint.h>
#include <string.h>
enum { CV_CODEC_VENDOR_TYPE=1, CV_CODEC_USAGE_PAGE=0xff73, CV_CODEC_USAGE=0x4343,
       CV_CODEC_VERSION=1, CV_CODEC_NONCE_SIZE=8 };
/* Selectors authenticated against IOKit bb948cde dispatch table + loads.
 * 0x10000 -> uint16 +0x10; +1 -> uint16 +0x12; +2 -> uint32 +0x14;
 * +3 -> uint32 +0x18. DataValue(0x10004) -> pointer +0x1c. */
enum { CV_VENDOR_PAGE=0x10000, CV_VENDOR_USAGE=0x10001,
       CV_VENDOR_VERSION=0x10002, CV_VENDOR_LENGTH=0x10003, CV_VENDOR_DATA=0x10004 };
enum { CV_CODEC_NULL_EVENT=1, CV_CODEC_WRONG_TYPE=2, CV_CODEC_BAD_LENGTH=4,
       CV_CODEC_NULL_DATA=8, CV_CODEC_BAD_VENDOR=16, CV_CODEC_BAD_TIME=32,
       CV_CODEC_HAS_SENDER=64 };
static inline unsigned cv_codec_copy_payload(unsigned char out[CV_CODEC_NONCE_SIZE],
                                             const void *data, int64_t length) {
 memset(out,0,CV_CODEC_NONCE_SIZE);
 if(length!=CV_CODEC_NONCE_SIZE)return CV_CODEC_BAD_LENGTH;
 if(!data)return CV_CODEC_NULL_DATA;
 memcpy(out,data,CV_CODEC_NONCE_SIZE);return 0;
}
static inline int cv_codec_parse_nonce(const char *hex,unsigned char out[CV_CODEC_NONCE_SIZE]) {
 if(!hex || strlen(hex)!=CV_CODEC_NONCE_SIZE*2)return -1;
 unsigned char parsed[CV_CODEC_NONCE_SIZE];
 for(unsigned i=0;i<CV_CODEC_NONCE_SIZE;i++) {
  unsigned n=0;
  for(unsigned j=0;j<2;j++) {
   unsigned char c=(unsigned char)hex[2*i+j];
   if(c>='0'&&c<='9')n=n*16+c-'0';
   else if(c>='a'&&c<='f')n=n*16+c-'a'+10;
   else return -1;
  }
  parsed[i]=(unsigned char)n;
 }
 memcpy(out,parsed,sizeof(parsed));return 0;
}
static inline void cv_codec_hex(char out[CV_CODEC_NONCE_SIZE*2+1],const unsigned char *data) {
 static const char digits[]="0123456789abcdef";
 for(unsigned i=0;i<CV_CODEC_NONCE_SIZE;i++){out[2*i]=digits[data[i]>>4];out[2*i+1]=digits[data[i]&15];}
 out[CV_CODEC_NONCE_SIZE*2]=0;
}
#endif
