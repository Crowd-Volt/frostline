#ifndef CV_OWNED_PORTRAIT_FIXTURE_DATA_H
#define CV_OWNED_PORTRAIT_FIXTURE_DATA_H
#include <stddef.h>
/* 4 finite controlled phases: A, ABC, AC, A-again. Pure encoded primary
 * colors/opaque interiors, transparent outside overlays: no alpha rounding. */
static inline void CVPortraitFixtureRGBA(unsigned phase,unsigned char *out) {
    for(unsigned y=0;y<32;y++)for(unsigned x=0;x<32;x++) {
        unsigned char *p=out+(y*32+x)*4;
        int green=phase==1 && x>=4 && x<20 && y>=4 && y<20;
        int blue=(phase==1 || phase==2) && x>=12 && x<28 && y>=12 && y<28;
        p[0]=blue || green?0:255;p[1]=green && !blue?255:0;p[2]=blue?255:0;p[3]=255;
    }
}
#endif
