/* The motion sample motion_sim.m serves to CoreMotion's readers, and the pure arithmetic it needs: the observer command's
 * text, checked, and the yaw and heading of an attitude. No Objective-C, so host tests compile it with ASan/UBSan
 * (canon/stack/runner/tests/test_motion_sim.py).
 *
 * Ported from x86Sim (https://github.com/x86sim/x86sim, host/simmotion/simmotion.m at
 * 629d26c87fa292bdafedea2974c3fece9ad1e837, GPL-3.0-or-later): kRest, yaw_of, unyaw and heading_of. The command text is
 * Frostline's (x86Sim reads a state file the launcher writes; here the host sends the sample on the observer's command
 * channel). */
#ifndef FL_MOTION_SAMPLE_H
#define FL_MOTION_SAMPLE_H

#include <math.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

/* One moment of motion. q is w, x, y, z and turns the device frame into the reference frame (x magnetic north, z up);
 * ua user acceleration and acc the raw accelerometer in g, rr rotation rate in rad/s, mf the magnetic field in
 * microtesla, all in the device frame. */
typedef struct { double q[4], ua[3], rr[3], mf[3], acc[3]; } fl_motion_sample;

/* Lying face up, still, in the earth's field of a mid latitude (22 uT north, 42 uT down). */
static const fl_motion_sample fl_motion_rest = { { 1, 0, 0, 0 }, { 0, 0, 0 }, { 0, 0, 0 }, { 22, 0, -42 }, { 0, 0, -1 } };

/* The most each value may be: what a phone's sensors read at their widest ranges (16 g, 2000 degrees a second), and a
 * field far above the earth's. A sample past them is refused, never clamped. */
enum { FL_MOTION_VALUES = 16 };
#define FL_MOTION_MAX_G 16.0
#define FL_MOTION_MAX_RATE 35.0
#define FL_MOTION_MAX_FIELD 5000.0

/* "q0 q1 q2 q3 ua0 ua1 ua2 rr0 rr1 rr2 mf0 mf1 mf2 acc0 acc1 acc2": 16 numbers separated by single spaces, nothing else.
 * The quaternion is normalized; one whose length is far from 1 (not in 0.5..2) is refused. -> true and *out set, or
 * false and *out untouched. */
static inline bool fl_motion_parse(const char *text, fl_motion_sample *out)
{
	double v[FL_MOTION_VALUES];
	const char *p = text;
	if (!p)
		return false;
	for (int i = 0; i < FL_MOTION_VALUES; i++) {
		if (i > 0) {
			if (*p != ' ')
				return false;
			p++;
		}
		if (!(*p == '-' || (*p >= '0' && *p <= '9')))   /* no blanks, plus signs, "inf" or "nan" words */
			return false;
		char *end = NULL;
		v[i] = strtod(p, &end);
		if (end == p || !isfinite(v[i]))
			return false;
		p = end;
	}
	if (*p != 0)
		return false;
	double n = sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2] + v[3] * v[3]);
	if (!(n >= 0.5 && n <= 2.0))
		return false;
	for (int i = 0; i < 3; i++) {
		if (fabs(v[4 + i]) > FL_MOTION_MAX_G || fabs(v[13 + i]) > FL_MOTION_MAX_G || fabs(v[7 + i]) > FL_MOTION_MAX_RATE ||
		    fabs(v[10 + i]) > FL_MOTION_MAX_FIELD)
			return false;
	}
	fl_motion_sample s;
	for (int i = 0; i < 4; i++)
		s.q[i] = v[i] / n;
	memcpy(s.ua, v + 4, sizeof s.ua);
	memcpy(s.rr, v + 7, sizeof s.rr);
	memcpy(s.mf, v + 10, sizeof s.mf);
	memcpy(s.acc, v + 13, sizeof s.acc);
	*out = s;
	return true;
}

/* CoreMotion's yaw of an attitude (-[CMAttitude yaw]) */
static inline double fl_motion_yaw_of(const double *q)
{
	return -atan2(2 * (q[1] * q[2] - q[0] * q[3]), 1 - 2 * (q[1] * q[1] + q[3] * q[3]));
}

/* the attitude turned about the vertical by -yaw: (cos(-yaw/2), 0, 0, sin(-yaw/2)) * q */
static inline void fl_motion_unyaw(double *q, double yaw)
{
	double c = cos(-yaw / 2), s = sin(-yaw / 2), w = q[0], x = q[1], y = q[2], z = q[3];
	q[0] = c * w - s * z;
	q[1] = c * x - s * y;
	q[2] = c * y + s * x;
	q[3] = c * z + s * w;
}

/* degrees clockwise from north of where the device's top points (its back when it stands upright), in the reference
 * frame whose x points north and z up */
static inline float fl_motion_heading_of(const double *q)
{
	double w = q[0], x = q[1], y = q[2], z = q[3];
	double hx = 2 * (x * y - w * z), hy = 1 - 2 * (x * x + z * z);
	if (hx * hx + hy * hy < 1e-6) {
		hx = -2 * (x * z + w * y);
		hy = -2 * (y * z - w * x);
	}
	double h = atan2(-hy, hx) * 180 / M_PI;
	return (float) (h < 0 ? h + 360 : h);
}

#endif
