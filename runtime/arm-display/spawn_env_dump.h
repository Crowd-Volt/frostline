/* metal-16 (AUDIT-spawn-env-dumps fix 2): one line of a hosted job's frames/<job>-spawn-env.txt (linux_child.c
 * linux_display_clone_image_redirect_envp). The dump keeps each variable verbatim for lab diagnostics, except the ones that
 * can carry a caller's or a test's data, which it writes as NAME=<n bytes>:
 *   FROSTLINE_SECRET_*      (--secret-env / --secret-arg file paths today; uniform for anything named so later)
 *   __mldr_secret*          (the --secret-arg values for the app's mldr, launcher.c)
 *   FROSTLINE_CHILD_ENV_*   (XCTest TestingEnvironmentVariables and a caller's child environment)
 *   FROSTLINE_GLASS_VS_TOKEN (the per-DisplayHost view-service token)
 * It runs in the raw clone child before the exec, so it calls nothing: no libc, no locks. Plain C:
 * tests/test_spawn_env_dump.py builds it with the host cc. */
#ifndef ARM_DISPLAY_SPAWN_ENV_DUMP_H
#define ARM_DISPLAY_SPAWN_ENV_DUMP_H

static int fl_spawn_env_prefix(const char *s, const char *prefix) {
    while (*prefix) if (*s++ != *prefix++) return 0;
    return 1;
}

static int fl_spawn_env_masked(const char *entry, const char *eq) {
    if (fl_spawn_env_prefix(entry, "FROSTLINE_SECRET_") || fl_spawn_env_prefix(entry, "__mldr_secret") ||
        fl_spawn_env_prefix(entry, "FROSTLINE_CHILD_ENV_"))
        return 1;
    return fl_spawn_env_prefix(entry, "FROSTLINE_GLASS_VS_TOKEN=") && eq == entry + 24;
}

/* Writes ENTRY's dump line, '\n' included, into LINE (CAP bytes, at least 32); returns its length. */
static int fl_spawn_env_line(const char *entry, char *line, int cap) {
    int n = 0;
    const char *eq = entry;
    while (*eq && *eq != '=') eq++;
    if (!*eq || !fl_spawn_env_masked(entry, eq)) {
        for (const char *p = entry; *p && n < cap - 2; p++) line[n++] = *p;
        line[n++] = '\n';
        return n;
    }
    unsigned long len = 0;
    for (const char *p = eq + 1; *p; p++) len++;
    char digits[24];
    int d = 0;
    do { digits[d++] = (char)('0' + len % 10); len /= 10; } while (len);
    int tail = 1 + 1 + d + 7 + 1 + 1;   /* "=<" digits " bytes>" "\n", and one spare as the verbatim path keeps */
    for (const char *p = entry; p < eq && n < cap - tail; p++) line[n++] = *p;
    line[n++] = '=';
    line[n++] = '<';
    while (d) line[n++] = digits[--d];
    for (const char *p = " bytes>"; *p; p++) line[n++] = *p;
    line[n++] = '\n';
    return n;
}
#endif
