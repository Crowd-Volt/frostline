/* touch_log.h: where the fingers were, for a recording that draws them (`record --video --touches`).
 *
 * The recorder makes the file FL_TOUCH_LOG in the frames folder when it begins and takes it away when it ends. Only while it is there does a
 * touch add a line: nothing about a touch is kept that nobody asked for (a PIN that is tapped is its places). A line is
 *   <CLOCK_MONOTONIC ns, the clock of display.present> <finger 0..4> <phase 0 down, 1 move, 2 up> <x> <y>
 * with x and y in points of the upright screen. The file stops at FL_TOUCH_LOG_MAX: some hours of a dragging finger. */
#ifndef FL_TOUCH_LOG_H
#define FL_TOUCH_LOG_H
#include <fcntl.h>
#include <stdio.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define FL_TOUCH_LOG "frostline-touches"
#define FL_TOUCH_LOG_MAX (16 << 20)

static inline void fl_touch_log(const char *path, unsigned finger, int phase, double x, double y) {
    /* never made here, never followed when it is a link, never waited for when it is a pipe */
    int fd = open(path, O_WRONLY | O_APPEND | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return;
    struct stat st;
    struct timespec now;
    char line[96];
    if (!fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_size < FL_TOUCH_LOG_MAX && !clock_gettime(CLOCK_MONOTONIC, &now)) {
        int n = snprintf(line, sizeof(line), "%llu %u %d %.1f %.1f\n", (unsigned long long)now.tv_sec * 1000000000ull + (unsigned long long)now.tv_nsec,
                         finger, phase, x, y);
        if (n > 0 && (size_t)n < sizeof(line)) (void)!write(fd, line, (size_t)n);
    }
    close(fd);
}
#endif
