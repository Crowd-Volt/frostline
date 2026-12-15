"""The transport's host C tests: ring_test.c (iohid_ring.h's writer against the reader transcribed from the genuine consumer),
codec_payload_test.c (iohid_codec_payload.h's copy bounds and nonce parsing) and open_policy_test.c (iohid_open_policy.h:
who may open the transport, and what a reader may send), compiled with the host cc and run.

Both are plain C with no Apple header; each exits 0 only when every check held (asserts stay on: no -DNDEBUG)."""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TRANSPORT = HERE.parent / 'iohid_transport.c'
CFLAGS = ['-O1', '-Wall', '-Wextra', '-Werror']


def function(head):
    """one function of iohid_transport.c, from its head to its closing brace at column 0"""
    source = TRANSPORT.read_text()
    start = source.index(head)
    return source[start:source.index('\n}\n', start)]


def build_and_run(source, *extra):
    with tempfile.TemporaryDirectory(prefix='iohid-host-c-') as tmp:
        exe = Path(tmp) / source.stem
        subprocess.run(['cc', *CFLAGS, '-o', str(exe), str(source), *extra], check=True, capture_output=True, text=True)
        return subprocess.run([str(exe)], capture_output=True, text=True, timeout=120)


class HostCTests(unittest.TestCase):
    def test_ring_writer_against_the_genuine_reader(self):
        p = build_and_run(HERE / 'ring_test.c')
        self.assertEqual(p.returncode, 0, (p.stdout + p.stderr)[-3000:])
        self.assertIn('"failures":0', p.stdout)

    def test_codec_payload_bounds_and_nonce_parsing(self):
        p = build_and_run(HERE / 'codec_payload_test.c')
        self.assertEqual(p.returncode, 0, (p.stdout + p.stderr)[-3000:])
        self.assertIn('PASS', p.stdout)

    def test_open_policy_same_process_readers_exclusive_primary(self):
        p = build_and_run(HERE / 'open_policy_test.c')
        self.assertEqual(p.returncode, 0, (p.stdout + p.stderr)[-3000:])
        self.assertIn('PASS', p.stdout)

    def test_events_reach_the_primary_ring_only(self):
        """UIKit's client keeps exclusive delivery: the publish and notify paths name no reader, so a reader's idle queue
        never receives an event or a data-available notification."""
        for name in ('static int commit_entry(', 'int cv_iohid_transport_publish(', 'static kern_return_t notify_locked(',
                     'int cv_iohid_transport_notify('):
            self.assertNotIn('reader', function(name).lower(), name)

    def test_the_transport_takes_every_reader_decision_from_the_policy_header(self):
        """SEC-3125 F1: each check is a tested iohid_open_policy.h function, and the transport calls it where it decides.
        No raw reader-slot comparison is left to drift from the tested one."""
        source = TRANSPORT.read_text()
        self.assertIsNone(re.search(r'\breader\s*(<|<=|>|>=)\s*-?\d', source), 'a raw reader comparison')
        self.assertRegex(function('static int handle_open('),
                         r'cv_iohid_open_facts facts = \{t->retired, lease_live, lease\.val, audit->val,')
        self.assertIn('cv_iohid_open_decide(&facts', function('static int handle_open('))
        self.assertIn('"readers-full"', function('static int handle_open('))   # no free slot: refused (F3)
        self.assertRegex(function('static int live_for('), r'int e = cv_iohid_reader_live\(.*\n.*message->val\);')
        handle = function('static int handle(struct cv_iohid_transport *t, mach_msg_header_t *h, size_t capacity)')
        self.assertIn('enum cv_iohid_route route = cv_iohid_route_for(reader, id);', handle)
        self.assertRegex(handle, r'if\(route == CV_IOHID_ROUTE_REFUSE\)\n\s*return refuse\(')
        self.assertRegex(handle, r'if\(route == CV_IOHID_ROUTE_READER_PROPERTIES\)return handle_reader_properties\(')
        self.assertRegex(function('static int handle_reader_properties('),
                         r'if\(!cv_iohid_reader_properties_shape\([^;]*\)\)\n\s*return refuse\(')
        self.assertIn('mask = cv_iohid_matching_for(reader, mask);', function('static int handle_copy_matching_services('))
        self.assertIn('cv_iohid_service_visible(reader,', function('static int handle_service_conforms_to('))
        self.assertIn('cv_iohid_service_visible(reader,', function('static int handle_service_property('))
        for name in ('handle_copy_matching_services', 'handle_clear_service_cache', 'handle_service_conforms_to',
                     'handle_service_property', 'handle_system_property', 'handle_register_service_changed',
                     'handle_queue_create', 'handle_start_stop', 'handle_reader_properties'):
            self.assertIn('live_for(t, reader, audit)', function('static int %s(' % name), name)

    def test_a_reader_queue_never_lands_in_the_primary_ring(self):
        """The primary's queue fields are written in the primary branch only (primary = cv_iohid_is_primary(reader))."""
        body = function('static int handle_queue_create(')
        self.assertIn('int primary = cv_iohid_is_primary(reader);', body)
        branch = body[body.index(' if(primary) {\n  t->region = region;'):]
        branch = branch[:branch.index(' } else {')]
        for field in ('t->region = ', 't->alias = ', 't->entry = ', 't->notification = ', 't->capacity = '):
            self.assertEqual(body.count(field), 1, field)
            self.assertIn(field, branch, field)
        failed = body[body.index(' if(!matched){'):]
        failed = failed[:failed.index('return refuse(t, h, IO_RETURN_NO_MEMORY, "queue-memory");')]
        for free in ('if(entry)mach_port_deallocate(self, entry);', 'if(alias && alias != region)mach_vm_deallocate(self, alias, size);',
                     'if(region)mach_vm_deallocate(self, region, size);'):
            self.assertIn(free, failed)   # F4: a failed setup gives its memory and entry back

    def test_reader_slot_and_primary_are_decided_once(self):
        """The reader slot is found in handle() only, primary is taken once from cv_iohid_is_primary, and every way a reader
        or the transport ends gives the reader's queue back."""
        source = TRANSPORT.read_text()
        handle = function('static int handle(struct cv_iohid_transport *t, mach_msg_header_t *h, size_t capacity)')
        pattern = r'\breader\s*=(?!=)'
        self.assertEqual(len(re.findall(pattern, source)), len(re.findall(pattern, handle)))   # set nowhere but handle()
        self.assertEqual(len(re.findall(pattern, handle)), 2)   # its -1 start and the slot whose connection received it
        self.assertIn('if(t->reader[i].connection == h->msgh_local_port)reader = (int)i;', handle)
        for name in ('static int handle_queue_create(', 'static int handle_start_stop('):
            body = function(name)
            self.assertEqual(len(re.findall(r'\bprimary\s*=(?!=)', body)), 1, name)
            self.assertIn('int primary = cv_iohid_is_primary(reader);', body)
        self.assertIn('reader_queue_release_locked(t, i);', function('static void close_reader_locked('))
        self.assertIn('reader_queue_release_locked(t, (int)i);', function('static int retire_locked(struct cv_iohid_transport *t, const char *reason) {'))

    def test_the_keyboard_service_lists_the_generic_desktop_keyboard_pair(self):
        """GameController builds GCKeyboard only for a service whose DeviceUsagePairs hold Generic Desktop / Keyboard (1 / 6);
        the keyboard keeps its page 7 / usage 6 primary pair for UIKit, and the digitizer lists only its own pair."""
        body = function('static int initialize_service(struct cv_iohid_transport *t) {')
        self.assertIn('kpage = 7, kusage = 6, gdpage = 1,', body)
        self.assertIn('const void *gdpair_values[] = {gdpagen, kusagen};', body)
        self.assertIn('const void *kpairs_values[] = {gdpair, kpair};', body)
        self.assertIn('kpairs_values, 2,', body)
        self.assertIn('const void *pairs_values[] = {pair};', body)
        self.assertIn('keyboard_property_values[] = {kpagen, kusagen,', body)
        self.assertEqual(body.count('CFRelease(gdpagen)'), 2)   # the success path and the fail path
        self.assertEqual(body.count('CFRelease(gdpair)'), 1)

    def test_only_page_7_usage_6_selects_the_keyboard(self):
        """The 1 / 6 pair is advertised only: matching and conforms still pick the keyboard on page 7 / usage 6 exactly, so a
        Generic Desktop match selects no service and a reader still sees the keyboard alone."""
        matching = function('static int matching_selects(const void *bytes, uint32_t length, char summary[96]) {')
        self.assertIn('if(page && page_value == 13)result = (usage && usage_value != 4) ? 0 : 1;', matching)
        self.assertIn('else if(page && page_value == 7)result = (usage && usage_value != 6) ? 0 : 2;', matching)
        self.assertIn('else if(page)result = 0;', matching)
        self.assertEqual(len(re.findall(r'page_value\s*(?:==|!=|<|>)', matching)), 2)
        conforms = function('static int handle_service_conforms_to(')
        self.assertIn('service_id == t->keyboard_registry_id && page == 7 && usage == 6, '
                      'service_id == t->registry_id && page == 13 && usage == 4);', conforms)
        self.assertEqual(len(re.findall(r'\bpage\s*(?:==|!=|<|>)', conforms)), 2)

if __name__ == '__main__':
    unittest.main()
