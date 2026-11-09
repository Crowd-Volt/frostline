/* Owned codec transcript data only, NEVER Apple event bytes or private layout.
 * All 32 pinned digitizer selectors b0000..b001f are observed through BOTH
 * integer and float APIs. Float values travel as exact IEEE754 binary64 bits.
 * Host tests exercise this data contract without loading Apple frameworks.
 */
#ifndef CV_IOHID_DIGITIZER_SNAPSHOT_H
#define CV_IOHID_DIGITIZER_SNAPSHOT_H
#include <stdint.h>
#include <string.h>
enum { CV_DIG_FIELDS=32, CV_DIG_TYPE=11, CV_DIG_BASE=0xb0000 };
struct cv_digitizer_node {
 uint32_t present,type,flags,timestamp_type,parent_matches,children;
 uint64_t timestamp,sender;
 int64_t attribute_length;
 int64_t integer[CV_DIG_FIELDS];
 uint64_t floating[CV_DIG_FIELDS];
};
struct cv_digitizer_snapshot {
 uint32_t sender_null,errors;
 struct cv_digitizer_node root,leaf;
};
/* Test contact identifiers encode a fresh opaque nonce; no hardware/service ID.
 * Little-endian definition is explicit and preserves every nonce bit, including
 * zeros and high bits. Distinct root/leaf IDs are stable across down/up. */
static inline uint32_t cv_digitizer_word(const unsigned char *p) {
 return (uint32_t)p[0]|((uint32_t)p[1]<<8)|((uint32_t)p[2]<<16)|((uint32_t)p[3]<<24);
}
static inline void cv_digitizer_nonce(const struct cv_digitizer_snapshot *s,unsigned char out[8]) {
 uint32_t words[2]={(uint32_t)s->root.integer[5],(uint32_t)s->root.integer[6]};
 for(unsigned i=0;i<8;i++)out[i]=(unsigned char)(words[i/4]>>(8*(i%4)));
}
static inline uint64_t cv_digitizer_bits(double d) { uint64_t u;memcpy(&u,&d,8);return u; }
static inline int cv_digitizer_node_same(const struct cv_digitizer_node *a,const struct cv_digitizer_node *b) {
 return a->present==b->present && a->type==b->type && a->flags==b->flags && a->timestamp_type==b->timestamp_type &&
 a->parent_matches==b->parent_matches && a->children==b->children && a->timestamp==b->timestamp && a->sender==b->sender &&
 a->attribute_length==b->attribute_length && !memcmp(a->integer,b->integer,sizeof(a->integer)) &&
 !memcmp(a->floating,b->floating,sizeof(a->floating));
}
static inline int cv_digitizer_same(const struct cv_digitizer_snapshot *a,const struct cv_digitizer_snapshot *b) {
 return a->sender_null==b->sender_null && a->errors==b->errors &&
 cv_digitizer_node_same(&a->root,&b->root) && cv_digitizer_node_same(&a->leaf,&b->leaf);
}
static inline int cv_digitizer_valid(const struct cv_digitizer_snapshot *s,unsigned phase) {
 if(phase>1 || s->errors || !s->sender_null)return 0;
 const struct cv_digitizer_node *r=&s->root,*l=&s->leaf;
 unsigned touch=phase==0,mask=phase==0?0x23:0x27;
 for(unsigned j=0;j<2;j++) {
  const struct cv_digitizer_node *n=j?l:r;
  if(!n->present || n->type!=11 || !n->parent_matches || !n->timestamp || n->timestamp_type || n->sender ||
     n->attribute_length || n->integer[7]!=(int64_t)mask || n->integer[8]!=1 || n->integer[9]!=(int64_t)touch ||
     n->integer[0x19]!=0 || n->integer[0x16]!=0 ||
     (n->flags & 0x30001u)!=(0x10001u|(touch?0x20000u:0u)) ||
     n->floating[0]!=cv_digitizer_bits(0.25) || n->floating[1]!=cv_digitizer_bits(0.75) ||
     n->floating[2]!=cv_digitizer_bits(0) || n->floating[0xa]!=cv_digitizer_bits(touch?0.5:0) ||
     n->floating[0xc]!=cv_digitizer_bits(0.125))return 0;
 }
 return r->children==1 && l->children==0 && r->timestamp==l->timestamp &&
 r->integer[4]==3 && l->integer[4]==2 && r->integer[3]==(int64_t)touch && l->integer[3]==0 &&
 r->integer[5]>=0 && (uint64_t)r->integer[5]<=UINT32_MAX && r->integer[6]>=0 && (uint64_t)r->integer[6]<=UINT32_MAX &&
 (uint64_t)l->integer[5]==((uint32_t)r->integer[5]^UINT32_C(0xa5a5a5a5)) &&
 (uint64_t)l->integer[6]==((uint32_t)r->integer[6]^UINT32_C(0x5a5a5a5a)) &&
 r->integer[0x18]==(int64_t)mask && l->integer[0x18]==0 &&
 l->floating[0x11]==cv_digitizer_bits(0.75) && l->floating[0x12]==cv_digitizer_bits(0.5) &&
 l->floating[0x13]==cv_digitizer_bits(0.25) && l->floating[0x14]==cv_digitizer_bits(7) &&
 l->floating[0x15]==cv_digitizer_bits(5);
}
/* Owned pipe control records, no pointers and no Apple protocol semantics.
 * G conveys the actual provider lease audit/generation, never the nonce.
 * H acknowledges the actual callback snapshot, not a per-touch/UI ack.
 */
struct cv_digitizer_grant { uint32_t audit[8];uint64_t generation;uint32_t phase; };
struct cv_digitizer_ack { struct cv_digitizer_grant binding;struct cv_digitizer_snapshot snapshot; };
#endif
