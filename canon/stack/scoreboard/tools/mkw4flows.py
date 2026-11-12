#!/usr/bin/env python3
"""lab 4 L4-0144: write the wave 4 draft flows into flows/<app>.json (python3 tools/mkw4flows.py flows). Drafted from apps/wave4/PLAN.md, the apps' own
sources (labels read at the pinned SHA) and the Mac first screens; NOT tuned on Linux (the honest pass)."""
import json, sys
from pathlib import Path
OUT = Path(sys.argv[1])
NV = 'not validated: wave 4 honest pass (L4-0144). Drafted from PLAN.md, the pinned source and the Mac first screen; never tuned on Linux'
FEEDS = {'dir': 'fixtures/feeds', 'port': 18990}
def X(name, fixture=None, **kw):
    f = {'exec': 'fixtures/%s/backend.py' % name, 'name': name}
    f.update(kw)
    return f
F = {}
F['pocketdex'] = {
 'launch': {'timeout_s': 150, 'expect_s': 40},
 'usable': {'wait_s': 45, 'any_label': ['Bulbasaur', 'PocketDex+', 'Gym'], 'min_colors': 30,
            'note': 'Mac first screen: the Pokedex grid filled from PokeAPI (public, read-only), tab bar PocketDex+/Gym/Items/search'},
 'core': {'gate': None, 'validated': NV, 'backend': 'public read-only: pokeapi.co (no account)',
   'why': 'the grid fills from PokeAPI and scrolls -> search "pika" finds Pikachu -> its detail page opens -> back -> the Gym tab opens',
   'steps': [
    {'expect': 'Bulbasaur', 'wait': 30, 'contains': True},
    {'screenshot': 'grid'},
    {'swipe': [200, 700, 200, 250, 600], 'note': 'scroll the grid'},
    {'wait': 2},
    {'changed': 'grid', 'min_pct': 5, 'note': 'the grid scrolled'},
    {'tap': [349, 821], 'note': 'the search tab button (bottom right on the Mac frame)'},
    {'wait': 2},
    {'type': 'pika'},
    {'expect': 'Pikachu', 'wait': 20, 'contains': True},
    {'screenshot': 'results'},
    {'tap_label': 'Pikachu', 'contains': True},
    {'wait': 3},
    {'changed': 'results', 'min_pct': 10, 'note': 'the detail page'},
    {'back': True},
    {'wait': 2},
    {'tap_label': 'Gym', 'until_wait': 10},
    {'wait': 3},
    {'alive': True}]}}
F['pandanap'] = {
 'launch': {'timeout_s': 150, 'expect_s': 40},
 'usable': {'wait_s': 30, 'min_colors': 30, 'note': 'Mac first screen: landscape SpriteKit menu (Continue: Level 1, 0/16) behind the ads consent pre-prompt "Our app wants to stay free for you" + Continue'},
 'core': {'gate': None, 'validated': NV,
   'why': 'dismiss the ads consent pre-prompt -> Continue: Level 1 opens the level scene -> a tap in the scene keeps the game running',
   'steps': [
    {'tap_any': ['Continue'], 'wait': 15, 'note': 'the consent pre-prompt (UIKit)'},
    {'wait': 3},
    {'tap_any': ['Allow', 'Ask App Not to Track', 'Do not consent', 'Consent'], 'wait': 8, 'optional': True,
     'note': 'ATT or UMP sheet after the pre-prompt, if any'},
    {'wait': 2},
    {'screenshot': 'menu'},
    {'tap': [371, 437], 'note': '"Continue: Level 1" (SpriteKit node; on the Mac frame at 1113,1310 px, portrait device coords)'},
    {'wait': 4},
    {'changed': 'menu', 'min_pct': 20, 'note': 'the level scene replaced the menu'},
    {'screenshot': 'level'},
    {'tap': [201, 437], 'note': 'a tap in the middle of the scene (blocks are removed by tapping)'},
    {'wait': 3},
    {'alive': True}]}}
F['amperfy'] = {
 'launch': {'timeout_s': 150, 'expect_s': 40},
 'fixtures': [X('navidrome')],
 'usable': {'wait_s': 30, 'any_label': ['Login', 'Username', 'Auto-Detect'], 'min_interactive': 2, 'note': 'Mac first screen: login (server URL, username, password, API Auto-Detect, Login)'},
 'core': {'gate': None, 'validated': NV,
   'why': 'log in to the lab Navidrome (fixture `navidrome`, http://127.0.0.1:4533, 4 generated tracks) -> the library syncs -> open the album -> play a track -> the server sees it played',
   'steps': [
    {'type': 'http://127.0.0.1:4533', 'focus': 'https://localhost/ampache', 'note': 'the server field (placeholder on the Mac frame)'},
    {'type': {'secret': 'navidrome.username'}, 'focus': 'Username', 'no_verify': True},
    {'type': {'secret': 'navidrome.password'}, 'focus': 'Password'},
    {'tap_label': 'Login', 'until_gone': 'Password', 'until_wait': 60},
    {'wait': 10, 'note': 'library sync'},
    {'tap_any': ['Albums'], 'wait': 60},
    {'tap_label': 'Wave4 Tones', 'contains': True, 'wait': 30},
    {'tap_label': 'Wave4 Tone A', 'contains': True, 'wait': 15},
    {'fixture_cmd': 'navidrome', 'args': ['has-played', '--wait', '30']},
    {'alive': True}]}}
F['gomap'] = {
 'launch': {'timeout_s': 150, 'expect_s': 40},
 'usable': {'wait_s': 30, 'min_colors': 30},
 'core': {'gate': None, 'validated': NV, 'backend': 'public read-only: api.openstreetmap.org + imagery tiles (no account)',
   'why': 'answer the location prompt -> the map draws -> a pan redraws it -> the app stays up',
   'steps': [
    {'tap_any': ['Allow While Using App', 'Allow Once', "Don’t Allow", 'OK', 'Continue'], 'wait': 10, 'optional': True},
    {'wait': 15, 'note': 'imagery and OSM data download'},
    {'not_blank': [0, 150, 402, 550], 'max_dominant': 0.9, 'wait': 30},
    {'screenshot': 'map'},
    {'swipe': [300, 450, 100, 450, 500]},
    {'wait': 6},
    {'changed': 'map', 'min_pct': 5},
    {'alive': True}]}}
F['mlem'] = {
 'launch': {'timeout_s': 150, 'expect_s': 40},
 'fixtures': [X('lemmy')],
 'usable': {'wait_s': 30, 'any_label': ['Log In', 'Sign Up', 'Welcome to Lemmy'], 'min_interactive': 1},
 'core': {'gate': None, 'validated': NV,
   'why': 'sign in to the lab Lemmy (fixture `lemmy`, https://127.0.0.1 over the lab CA) with the throwaway user -> the Local feed shows the seeded posts -> open one -> its comment shows -> the session survives',
   'steps': [
    {'tap_label': 'Log In', 'until': 'Sign In to Lemmy', 'until_wait': 10},
    {'type': '127.0.0.1', 'focus': 'example.com'},
    {'tap_label': 'Next', 'until': 'Username', 'until_wait': 30},
    {'type': {'secret': 'lemmy.username'}, 'focus': 'Username', 'no_verify': True},
    {'type': {'secret': 'lemmy.password'}, 'focus': 'Password'},
    {'tap_label': 'Sign In', 'until_gone': 'Password', 'until_wait': 30},
    {'tap_any': ['Dismiss', 'Not Now', 'OK'], 'wait': 5, 'optional': True},
    {'expect': 'Hello from the Frostline lab', 'wait': 40, 'contains': True},
    {'tap_label': 'Hello from the Frostline lab', 'contains': True},
    {'expect': 'Seeded comment', 'wait': 20, 'contains': True},
    {'alive': True}]}}
F['voyager'] = {
 'launch': {'timeout_s': 180, 'expect_s': 50},
 'fixtures': [X('lemmy')],
 'usable': {'wait_s': 40, 'min_colors': 20, 'note': 'Mac first screen (Blacksmith build): guest All feed from lemmy.zip, tab bar Posts/Inbox/lemmy.zip/Search/Settings'},
 'core': {'gate': None, 'validated': NV,
   'why': 'log in to the lab Lemmy (https://127.0.0.1: Voyager takes a hostname with a dot, https only) -> the feed shows the seeded posts -> open one -> its comment shows',
   'steps': [
    {'tap_any': ['lemmy.zip', 'Profile', 'Log in', 'Login', 'Add account'], 'wait': 20, 'note': 'the account tab, labelled by its guest instance on the Mac frame'},
    {'tap_any': ['Log in', 'Login', 'Add account', 'Log In'], 'wait': 10, 'optional': True},
    {'wait': 2},
    {'type': '127.0.0.1'},
    {'key': 'return'},
    {'wait': 5},
    {'type': {'secret': 'lemmy.username'}, 'no_verify': True},
    {'key': 'tab', 'optional': True},
    {'tap_any': ['Password'], 'wait': 5, 'optional': True},
    {'type': {'secret': 'lemmy.password'}},
    {'key': 'return'},
    {'wait': 8},
    {'tap_any': ['Home', 'Posts'], 'wait': 10, 'optional': True},
    {'not_blank': [0, 150, 402, 550], 'wait': 30},
    {'expect': 'Hello from the Frostline lab', 'wait': 40, 'contains': True},
    {'tap_label': 'Hello from the Frostline lab', 'contains': True},
    {'expect': 'Seeded comment', 'wait': 20, 'contains': True},
    {'alive': True}]}}
F['kiwix'] = {
 'launch': {'timeout_s': 150, 'expect_s': 40},
 'usable': {'wait_s': 40, 'any_label': ['Explore', 'Wikipedia', 'Library'], 'min_interactive': 2,
            'note': 'Mac first screen: the Explore sheet (Wikipedia, Wikibooks, ... TED, StackExchange; catalog fetched from the network) over the tab bar Explore/Downloads/Library/Hotspot'},
 'core': {'gate': None, 'validated': NV + '; fixed from the Mac frame (the app opens on the Explore sheet: no Done/Library taps first)',
   'backend': 'public read-only: library.kiwix.org catalog + download.kiwix.org (no account); the lab ZIM (fixture labfiles, http://127.0.0.1:18991/wave4.zim) needs the document picker, which this version offers only through Open File',
   'why': 'the online catalog lists its categories -> Wikipedia opens its list of ZIM files',
   'steps': [
    {'expect': 'Wikipedia', 'wait': 40},
    {'tap_label': 'Wikipedia', 'wait': 10},
    {'wait': 8, 'note': 'the category list loads'},
    {'min_interactive': 4},
    {'alive': True}]}}
F['lichess'] = {
 'launch': {'timeout_s': 180, 'expect_s': 50},
 'usable': {'wait_s': 40, 'min_colors': 20, 'note': 'Mac first screen: Home (Good evening, Sign in, Play button, tab bar Home/Puzzles/Learn/Watch/More) behind the notifications alert'},
 'core': {'gate': None, 'validated': NV,
   'why': 'offline: open an over-the-board game -> the board draws -> a pawn moves e2-e4',
   'steps': [
    {'tap_any': ["Don\u2019t Allow", 'Allow'], 'wait': 10, 'optional': True, 'note': 'the notifications alert over Home (Mac frame)'},
    {'tap_any': ['Play', 'Tools', 'Over the board'], 'wait': 20},
    {'tap_any': ['Over the board'], 'wait': 15, 'optional': True},
    {'tap_any': ['Play', 'Start'], 'wait': 10, 'optional': True},
    {'wait': 3},
    {'screenshot': 'board'},
    {'not_blank': [0, 200, 402, 402], 'wait': 20},
    {'swipe': [226, 548, 226, 446, 500], 'note': 'e2 to e4 on a full-width board starting near y=200 (draft; fix from the Mac frame)'},
    {'wait': 2},
    {'changed': 'board', 'min_pct': 0.5, 'region': [0, 200, 402, 402]},
    {'alive': True}]}}
F['twine'] = {
 'launch': {'timeout_s': 180, 'expect_s': 50},
 'fixtures': [FEEDS],
 'usable': {'wait_s': 40, 'any_label': ['Get started', 'Build your feed'], 'min_colors': 10},
 'core': {'gate': None, 'validated': NV,
   'why': 'onboarding -> add the lab RSS feed (http://127.0.0.1:18990/wave4.xml, 5 items) -> the items list -> open one',
   'steps': [
    {'tap_label': 'Get started', 'wait': 20},
    {'wait': 3},
    {'tap_any': ['Add feed', 'Add'], 'wait': 15},
    {'type': 'http://127.0.0.1:18990/wave4.xml', 'focus': 'Feed link'},
    {'tap_any': ['Add', 'Done', 'Save'], 'wait': 10},
    {'wait': 5},
    {'tap_any': ['Done', 'Save', 'OK'], 'wait': 10, 'optional': True},
    {'expect': 'Wave4 item 1', 'wait': 40, 'contains': True},
    {'tap_label': 'Wave4 item 1', 'contains': True},
    {'wait': 4},
    {'alive': True}]}}
F['vlc'] = {
 'launch': {'timeout_s': 180, 'expect_s': 50},
 'fixtures': [X('labfiles')],
 'usable': {'wait_s': 40, 'any_label': ['Video', 'Audio', 'Network', 'Done', 'File Sync'], 'min_interactive': 2, 'note': 'Mac first screen: onboarding sheet page 1/4 (File Sync, Done)'},
 'core': {'gate': None, 'validated': NV + '; Done step added from the Mac frame after w4-i (the draft missed the onboarding sheet)',
   'why': 'Network tab -> Open Network Stream -> the lab MP4 (fixture labfiles, http://127.0.0.1:18991/sample.mp4) plays: frames change',
   'steps': [
    {'tap_any': ['Done'], 'wait': 15, 'note': 'the onboarding sheet (page 1/4, File Sync) on the Mac frame'},
    {'tap_any': ['OK', 'Continue', 'Not Now', "Don’t Allow"], 'wait': 5, 'optional': True},
    {'tap_label': 'Network', 'wait': 15},
    {'tap_label': 'Open Network Stream', 'contains': True, 'wait': 15},
    {'type': 'http://127.0.0.1:18991/sample.mp4'},
    {'tap_label': 'Open Network Stream', 'contains': True, 'index': 1, 'wait': 10},
    {'wait': 8},
    {'screenshot': 'p1'},
    {'wait': 4},
    {'changed': 'p1', 'min_pct': 0.5, 'note': 'the timecode or the frame advanced'},
    {'alive': True}]}}
F['mattermost'] = {
 'launch': {'timeout_s': 180, 'expect_s': 50},
 'fixtures': [X('mattermost')],
 'usable': {'wait_s': 40, 'any_label': ['Connect', 'Connect to your server', 'Server URL'], 'min_interactive': 1, 'note': 'Mac first screen (Blacksmith build): Connect to your server behind the notifications alert'},
 'core': {'gate': None, 'validated': NV,
   'why': 'connect to the lab Mattermost (fixture `mattermost`, http://127.0.0.1:8065) -> log in with the throwaway user -> Town Square -> post a message (server confirms) -> a message from the second user arrives live',
   'steps': [
    {'tap_any': ["Don\u2019t Allow", 'Allow'], 'wait': 10, 'optional': True, 'note': 'the notifications alert over Connect to your server (Mac frame)'},
    {'type': 'http://127.0.0.1:8065', 'focus': 'Server URL'},
    {'tap_any': ['Display Name', 'Display name'], 'wait': 5, 'optional': True},
    {'type': 'Lab', 'optional': True},
    {'tap_label': 'Connect', 'until_gone': 'Connect', 'until_wait': 40},
    {'type': {'secret': 'mattermost.username'}, 'focus': 'Username', 'no_verify': True},
    {'type': {'secret': 'mattermost.password'}, 'focus': 'Password'},
    {'tap_label': 'Log In', 'until_gone': 'Password', 'until_wait': 40},
    {'tap_any': ['Not now', 'Not Now', "Don’t Allow", 'Allow', 'Skip'], 'wait': 8, 'optional': True},
    {'expect': 'Welcome to the wave 4 lab team', 'wait': 40, 'contains': True},
    {'type': 'hello from wave4', 'focus': 'Write to Town Square'},
    {'tap_any': ['Send', 'send'], 'wait': 10},
    {'fixture_cmd': 'mattermost', 'args': ['has-post', 'hello from wave4', '--wait', '20']},
    {'fixture_cmd': 'mattermost', 'args': ['peer-post', 'peer message for wave4']},
    {'expect': 'peer message for wave4', 'wait': 20, 'contains': True},
    {'alive': True}]}}
F['enteauth'] = {
 'launch': {'timeout_s': 180, 'expect_s': 50},
 'usable': {'wait_s': 40, 'any_label': ['Use without backups', 'without backups', 'Log in', 'New to Ente'], 'min_interactive': 1},
 'core': {'gate': None, 'validated': NV,
   'why': 'offline: use without backups -> add a code manually (a per-run TOTP key from the totp fixture) -> the code row shows a 6-digit TOTP -> search finds it',
   'steps': [
    {'tap_label': 'without backups', 'contains': True, 'wait': 20},
    {'tap_any': ['I understand', 'Ok', 'OK', 'Continue', 'Yes'], 'wait': 10, 'optional': True},
    {'wait': 3},
    {'tap_any': ['Enter details manually', 'Enter a setup key', 'Add'], 'wait': 15},
    {'tap_any': ['Enter details manually', 'Enter a setup key'], 'wait': 5, 'optional': True},
    {'type': 'Wave4', 'focus': 'Issuer'},
    {'type': 'lab@example.com', 'focus': 'Account'},
    {'type': {'secret': 'totp.secret'}, 'focus': 'Secret', 'note': 'L4-0149: a per-run TOTP key from the totp fixture (0600 secrets file outside the repo), typed with type --secret from stdin'},
    {'tap_any': ['Save', 'Add'], 'wait': 10},
    {'expect': 'Wave4', 'wait': 15, 'contains': True},
    {'alive': True}]}}
F['enteauth']['fixtures'] = [X('totp')]   # L4-0149: the per-run TOTP key
F['homeassistant'] = {
 'launch': {'timeout_s': 180, 'expect_s': 50},
 'fixtures': [X('homeassistant')],
 'usable': {'wait_s': 40, 'any_label': ['Connect to my Home Assistant', 'Home Assistant Companion App'], 'min_interactive': 1, 'note': 'Mac first screen (Blacksmith build): onboarding, Connect to my Home Assistant / Learn more'},
 'core': {'gate': None, 'validated': NV + ' ; first step fixed from the Mac frame',
   'why': 'onboarding -> enter the lab server address (fixture homeassistant, demo mode, http://127.0.0.1:8123) -> log in with the throwaway owner in the web view -> the dashboard draws',
   'steps': [
    {'tap_label': 'Connect to my Home Assistant', 'wait': 15, 'note': 'the onboarding button (Mac frame)'},
    {'tap_any': ['Enter address manually', 'Enter manually'], 'wait': 30},
    {'type': 'http://127.0.0.1:8123'},
    {'tap_any': ['Connect', 'Next'], 'wait': 10},
    {'wait': 10},
    {'type': {'secret': 'homeassistant.username'}, 'focus': 'Username', 'no_verify': True},
    {'type': {'secret': 'homeassistant.password'}, 'focus': 'Password'},
    {'tap_any': ['Log in', 'Log In'], 'wait': 10},
    {'tap_any': ['Skip', 'Not Now', "Don’t Allow", 'Continue'], 'repeat': 3, 'wait': 15, 'optional': True},
    {'expect_gone': 'Invalid redirect URI', 'wait': 5, 'note': 'L4-0144 after w4-g: not_blank + alive passed on the auth page showing this error (a false pass, reported as a fail)'},
    {'expect_gone': 'Password', 'wait': 20, 'note': 'the login form is gone'},
    {'not_blank': [0, 150, 402, 600], 'wait': 40},
    {'alive': True}]}}
F['organicmaps'] = {
 'launch': {'timeout_s': 240, 'expect_s': 60},
 'usable': {'wait_s': 60, 'min_colors': 10, 'any_label': ['Allow While Using App', 'Search', 'Allow Once'],
            'note': 'Mac first screen (Blacksmith build): the map UI (layers, zoom, bottom bar) on a flat land-colour world map, behind the location alert'},
 'core': {'gate': None, 'validated': NV + '; step list fixed from the Mac frame only (the world map is one flat colour there, so a drawn-map check is not a core step)',
   'why': 'offline: answer the location alert -> the bottom bar search (World.mwm, bundled) finds "Paris"',
   'steps': [
    {'tap_any': ['Allow While Using App', 'Allow Once'], 'wait': 20},
    {'wait': 3},
    {'tap': [150, 815], 'note': 'the search button of the bottom bar (Mac frame)'},
    {'wait': 3},
    {'type': 'Paris'},
    {'expect': 'Paris', 'wait': 20, 'contains': True},
    {'alive': True}]}}
F['streamyfin'] = {
 'launch': {'timeout_s': 180, 'expect_s': 60},
 'fixtures': [X('jellyfin')],
 'usable': {'wait_s': 40, 'any_label': ['Connect', 'Enter the URL to your Jellyfin server', 'Allow'], 'min_interactive': 1, 'note': 'Mac first screen (Blacksmith build): server URL screen behind the notifications alert'},
 'core': {'gate': None, 'validated': NV,
   'why': 'connect to the lab Jellyfin (fixture jellyfin, shared with Swiftfin) -> log in -> Home lists the clips -> play one -> the server records playback',
   'steps': [
    {'tap_any': ["Don\u2019t Allow", 'Allow'], 'wait': 15, 'note': 'the notifications alert over the server screen (Mac frame)'},
    {'tap': [201, 370], 'note': 'the server URL field (Mac frame)'},
    {'type': 'http://127.0.0.1:8096'},
    {'tap_label': 'Connect', 'wait': 20},
    {'type': {'secret': 'jellyfin.username'}, 'focus': 'Username', 'no_verify': True},
    {'type': {'secret': 'jellyfin.password'}, 'focus': 'Password'},
    {'tap_any': ['Log in', 'Login', 'Log In'], 'wait': 20},
    {'expect': 'Frostline', 'wait': 40, 'contains': True},
    {'tap_label': 'Frostline Test Pattern', 'contains': True},
    {'tap_any': ['Play'], 'wait': 15},
    {'fixture_cmd': 'jellyfin', 'args': ['has-played', '--wait', '30']},
    {'alive': True}]}}
# lab 4 L4-0145: these flows were redrafted step by step from the apps' upstream tests and source (evidence in each step's note);
# their JSON files are now the source of truth and are not rewritten from the drafts above unless --all is given
REDRAFTED = {'voyager', 'lichess', 'mattermost', 'streamyfin', 'organicmaps', 'enteauth'}   # L4-0151: enteauth = lab 3 v56's walk + return-and-scroll
for name, f in F.items():
    if name in REDRAFTED and '--all' not in sys.argv:
        continue
    f.setdefault('wave', 4)
    (OUT / ('%s.json' % name)).write_text(json.dumps(f, indent=1, ensure_ascii=False) + '\n')
print(len(F))
