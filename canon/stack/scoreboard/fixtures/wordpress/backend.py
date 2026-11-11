#!/usr/bin/env python3
"""WordPress site for the WordPress iOS app's self-hosted sign-in (wave 5, lab 4 turn 48, L4-0147).

  backend.py up | down | status
  backend.py has-post TITLE       ok when a post (any status) has this title
  backend.py requests [--want authorize]   the server's non-asset requests so far: method, path (no query string), status;
                                  with --want authorize, ok only once wp-login succeeded and served authorize-application (L4-0149)

Install (user-local, turn 48): PHP 8.3.6 CLI + extensions from Ubuntu noble arm64 .debs (`apt-get download` + `dpkg -x` into
~/.local/opt/php-8.3, sha256s in DEBS.sha256; no system install); WordPress 7.1.4 (checked against its .sha1), the
sqlite-database-integration 3.1.3 plugin (WordPress.org's SQLite driver, so no MySQL) and WP-CLI 2.12.0 (checked against its
.sha512) in ~/.local/opt/wordpress-7.1.4. The install directory is never written.

up:   a fresh WORK (0700): a copy of WordPress with the SQLite drop-in (DB in WORK/db), our wp-config.php (random salts;
      WP_HOME http://127.0.0.1:8095; WP_ENVIRONMENT_TYPE local, so application passwords work over http; WP_HTTP_BLOCK_EXTERNAL,
      no updater, no cron, no email); `wp core install` with one throwaway admin (random name and password, only in
      WORK/secrets.json, 0600: username, password) and one seeded post "Hello from the Frostline lab"; then PHP's built-in
      server on 127.0.0.1:8095 only (4 workers) under the outbound guard (netguard.c, LD_PRELOAD, loopback binds only).
      lab 4 t50 (L4-0149): pretty permalinks (/%postname%/) and a front-controller router (WORK/router.php), so the REST root
      is /wp-json/ as on a hosted site. The app asserts it (Modules/Sources/WordPressKit/WordPressOrgRestApi.swift:52
      `assert(apiURL.lastPathComponent == "wp-json")`): with plain permalinks (/index.php?rest_route=/) the Debug build trapped
      right after the application-password sign-in (MEASURED t50: SIGTRAP, "Not a REST API URL").
down: stops the server by PID (exact argv) and deletes WORK (site, database, accounts).
Prints one JSON line. Credentials are never printed."""
import argparse, json, os, re, secrets, shutil, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import fx  # noqa: E402
import guard  # noqa: E402

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/wordpress'
PHP_ROOT = HOME / '.local/opt/php-8.3'
PHP = PHP_ROOT / 'usr/bin/php8.3'
WP_OPT = HOME / '.local/opt/wordpress-7.1.4'
PORT = 8095
URL = 'http://127.0.0.1:%d' % PORT
EXT = ['ctype', 'dom', 'fileinfo', 'iconv', 'mbstring', 'pdo', 'pdo_sqlite', 'sqlite3', 'simplexml', 'xml', 'xmlreader', 'xmlwriter',
       'tokenizer', 'phar', 'curl', 'gd', 'exif', 'posix']


def php_args():
    e = PHP_ROOT / 'usr/lib/php/20230831'
    a = ['-n', '-d', 'extension_dir=%s' % e, '-d', 'memory_limit=512M', '-d', 'upload_max_filesize=64M', '-d', 'post_max_size=64M',
         '-d', 'date.timezone=UTC']
    for x in EXT:
        a += ['-d', 'extension=%s' % x]
    return [str(PHP)] + a


def php_env(work, base=None):
    lib = PHP_ROOT / 'usr/lib/aarch64-linux-gnu'
    env = dict(base or os.environ, HOME=str(work), PHP_CLI_SERVER_WORKERS='4', WP_CLI_CACHE_DIR=str(Path(work) / 'wpcli-cache'))
    env['LD_LIBRARY_PATH'] = ':'.join(x for x in (str(lib), env.get('LD_LIBRARY_PATH', '')) if x)
    return env


def wp(work, *args, env=None, timeout=120):
    return subprocess.run(php_args() + [str(WP_OPT / 'wp-cli.phar'), '--path=%s' % (Path(work) / 'site'), '--skip-plugins', '--skip-themes']
                          + list(args), env=env or php_env(work), capture_output=True, text=True, timeout=timeout, cwd=str(work))


def wp_config(work):
    salts = ''.join("define('%s', '%s');\n" % (k, secrets.token_urlsafe(48)) for k in (
        'AUTH_KEY', 'SECURE_AUTH_KEY', 'LOGGED_IN_KEY', 'NONCE_KEY', 'AUTH_SALT', 'SECURE_AUTH_SALT', 'LOGGED_IN_SALT', 'NONCE_SALT'))
    return ("<?php\n// Frostline lab fixture (lab 4 L4-0147): throwaway, loopback only\n"
            "define('DB_NAME', 'wordpress'); define('DB_USER', ''); define('DB_PASSWORD', ''); define('DB_HOST', 'localhost');\n"
            "define('DB_CHARSET', 'utf8mb4'); define('DB_COLLATE', '');\n"
            "define('DB_DIR', '%s'); define('DB_FILE', 'wordpress.sqlite');\n" % (Path(work) / 'db') + salts +
            "$table_prefix = 'wp_';\n"
            "define('WP_HOME', '%s'); define('WP_SITEURL', '%s');\n" % (URL, URL) +
            "define('WP_ENVIRONMENT_TYPE', 'local'); define('WP_DEBUG', false);\n"
            "define('WP_HTTP_BLOCK_EXTERNAL', true); define('AUTOMATIC_UPDATER_DISABLED', true); define('WP_AUTO_UPDATE_CORE', false);\n"
            "define('DISABLE_WP_CRON', true); define('DISALLOW_FILE_MODS', true);\n"
            "if (!defined('ABSPATH')) { define('ABSPATH', __DIR__ . '/'); }\nrequire_once ABSPATH . 'wp-settings.php';\n")


ROUTER = ("<?php\n// lab 4 L4-0149: front controller for PHP's built-in server (what .htaccess does under Apache)\n"
          "$root = $_SERVER['DOCUMENT_ROOT'];\n"
          "$path = parse_url(urldecode($_SERVER['REQUEST_URI']), PHP_URL_PATH) ?: '/';\n"
          "if ($path !== '/' && file_exists($root . $path)) { return false; }\n"
          "$_SERVER['SCRIPT_NAME'] = '/index.php'; $_SERVER['PHP_SELF'] = '/index.php'; $_SERVER['SCRIPT_FILENAME'] = $root . '/index.php';\n"
          "chdir($root); require $root . '/index.php';\n")


def up(a):
    work = Path(a.work)
    if not PHP.is_file() or not (WP_OPT / 'wordpress/wp-settings.php').is_file():
        return fx.out(ok=False, error='PHP or WordPress is not installed (see the docstring)')
    fx.stop_exact(fx.read_state(work).get('pid'), 'php', str(work / 'site'))
    if not fx.port_free(PORT):
        return fx.out(ok=False, error='127.0.0.1:%d is busy' % PORT)
    t = time.time()
    work = fx.fresh_work(work)
    site = work / 'site'
    shutil.copytree(WP_OPT / 'wordpress', site)
    (work / 'db').mkdir(mode=0o700)
    plug = site / 'wp-content/plugins/sqlite-database-integration'
    shutil.copytree(WP_OPT / 'sqlite-database-integration', plug)
    dropin = (plug / 'db.copy').read_text()
    dropin = dropin.replace("'{SQLITE_IMPLEMENTATION_FOLDER_PATH}'", "__DIR__ . '/plugins/sqlite-database-integration'")
    dropin = dropin.replace('{SQLITE_PLUGIN}', 'sqlite-database-integration/load.php')
    (site / 'wp-content/db.php').write_text(dropin)
    (site / 'wp-config.php').write_text(wp_config(work))
    user, pw = fx.new_user('labadmin'), fx.new_password()
    sp = fx.write_secrets(work, {'username': user, 'password': pw})
    so = guard.build(work)
    env = guard.guarded_env(work, so, php_env(work, dict(os.environ, FROSTLINE_FIXTURE_LOOPBACK_BIND='1')))
    r = wp(work, 'core', 'install', '--url=%s' % URL, '--title=Frostline Lab', '--admin_user=%s' % user, '--admin_password=%s' % pw,
           '--admin_email=%s@lab.invalid' % user, '--skip-email', env=env)
    if r.returncode:
        shutil.rmtree(work, ignore_errors=True)
        return fx.out(ok=False, error='wp core install rc=%d: %s' % (r.returncode, (r.stderr or '')[-200:].replace(pw, '<pw>')))
    wp(work, 'post', 'create', '--post_title=Hello from the Frostline lab', '--post_content=A seeded post on the lab WordPress.',
       '--post_status=publish', env=env)
    wp(work, 'rewrite', 'structure', '/%postname%/', env=env)   # L4-0149: REST root /wp-json/ (see the docstring)
    (work / 'router.php').write_text(ROUTER)
    p = subprocess.Popen(php_args() + ['-S', '127.0.0.1:%d' % PORT, '-t', str(site), str(work / 'router.php')], env=env, cwd=str(site), stdout=open(work / 'server.log', 'ab'),
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    fx.write_state(work, pid=p.pid)
    if not fx.wait_http(URL + '/xmlrpc.php', 30, p, ok_codes=(200, 405)):
        fx.stop_exact(p.pid, 'php', str(site))
        return fx.out(ok=False, error='the PHP server did not answer')
    rest = fx.wait_http(URL + '/wp-json/wp/v2/posts', 20, p)
    if not guard.loaded(p.pid, so):
        fx.stop_exact(p.pid, 'php', str(site))
        return fx.out(ok=False, error='the outbound guard is not loaded in php')
    lst = fx.listeners([PORT])
    return fx.out(ok=bool(rest) and fx.loopback_only(lst), api=URL, listen=lst, rest=rest, secrets=str(sp), seconds=round(time.time() - t, 1))


def down(a):
    work = Path(a.work)
    blocked = guard.blocked(work)
    pid = fx.stop_exact(fx.read_state(work).get('pid'), 'php', str(work / 'site'))
    shutil.rmtree(work, ignore_errors=True)
    return fx.out(ok=True, stopped=pid, data_deleted=not work.exists(), port_free=fx.port_free(PORT), blocked_outbound=blocked)


def status(a):
    st = fx.read_state(Path(a.work))
    return fx.out(ok=fx.alive(st.get('pid')) and fx.wait_http(URL + '/xmlrpc.php', 5, ok_codes=(200, 405)) is not None, pid=st.get('pid'))


def has_post(a):
    work = Path(a.work)
    r = wp(work, 'post', 'list', '--post_type=post', '--post_status=any', '--fields=post_title', '--format=json', timeout=60)
    try:
        titles = [x['post_title'] for x in json.loads(r.stdout)]
    except ValueError:
        return fx.out(ok=False, error='wp post list failed rc=%d' % r.returncode)
    return fx.out(ok=a.title in titles, title=a.title, posts=len(titles))


def requests(a):
    """lab 4 L4-0149: what the app and its sign-in sheet asked for, to tell a failed wp-login (200 back to wp-login) from a
    page that loaded but did not draw. Paths only: query strings and bodies are never read or printed."""
    try:
        log = (Path(a.work) / 'server.log').read_text(errors='replace')
    except OSError:
        return fx.out(ok=False, error='no server log')
    rows = []
    # 'HOST:PORT [STATUS]: METHOD PATH' (php -S; the status can follow on the next line as '[pid] STATUS' with 4 workers)
    for m in re.finditer(r'\[(\d{3})\]: ([A-Z]+) (/[^ ?\n]*)|: ([A-Z]+) (/[^ ?\n]*)\n\[\d+\] (\d{3})', log):
        st, meth, path = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(6), m.group(4), m.group(5))
        if path.startswith(('/wp-includes/', '/wp-content/')) or path.endswith(('.css', '.js', '.svg', '.png')):
            continue
        rows.append('%s %s %s' % (meth, path, st))
    login_ok = [i for i, r in enumerate(rows) if r == 'POST /wp-login.php 302']
    after = [r for r in rows[login_ok[-1]:] if r == 'GET /wp-admin/authorize-application.php 200'] if login_ok else []
    out = dict(requests=rows[-40:], login_posts=sum(r.startswith('POST /wp-login.php') for r in rows), login_ok=len(login_ok),
               authorize_after_login=len(after))
    # --want authorize: ok only once the sign-in reached the Authorize Application page (a check a flow can poll)
    return fx.out(ok=bool(after) if a.want == 'authorize' else True, **out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'has-post', 'requests'])
    ap.add_argument('--want', choices=['authorize'], help='requests: ok only when the sign-in reached the authorize page')
    ap.add_argument('title', nargs='?')
    ap.add_argument('--work', default=str(D_WORK))
    a = ap.parse_args()
    if a.cmd == 'has-post' and not a.title:
        ap.error('has-post TITLE')
    return {'up': up, 'down': down, 'status': status, 'has-post': has_post, 'requests': requests}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
