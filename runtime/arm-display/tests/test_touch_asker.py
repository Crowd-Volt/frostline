"""Who gets the service that touches come through, and what a question gets that comes before the host knows the app (touch_asker.h).

MEASURED: 3 of 1,262 starts ended with an app that showed its picture and heard no touch, because its question for the service came
before the one that tells the host who the app is, and was refused."""
import tempfile
import unittest
from pathlib import Path

from test_held_refusal import DISPLAY, function, run_c

HERE = Path(__file__).resolve().parent.parent
ASK = r'''
#include <stdio.h>
#include <string.h>
#include "touch_asker.h"
enum { HOST=100, APP=200, OTHER=300 };
static struct touch_host h; static struct touch_askers q; static unsigned long long now=1000;
static void words(unsigned *w,long pid,unsigned version) { for(int i=0;i<8;i++)w[i]=501; w[5]=(unsigned)pid; w[7]=version; }
static const char *word(enum touch_answer a) { return a==TOUCH_YES?"yes":a==TOUCH_NO?"no":"waits"; }
static int child; static void phone(long app) { memset(&h,0,sizeof(h)); h.self=HOST; h.app=app; child=1; }
static void knows(long pid,unsigned version) { h.is_known=1; words(h.known,pid,version); }
static void ask(const char *who,long pid,unsigned version) { unsigned w[8]; words(w,pid,version); enum touch_answer a=touch_answer(w,child,&h,0);
 if(a==TOUCH_WAIT&&!touch_asker_add(&q,(unsigned)pid,w,now))a=TOUCH_NO;
 printf(" %s=%s",who,word(a)); }
static void answers(void) { struct touch_asker a; enum touch_answer said; int any=0;
 while((said=touch_asker_next(&q,&h,now,&a))!=TOUCH_WAIT){ any=1; printf(" %u:%s@%llu",a.words[5],word(said),now-a.since_ms); } if(!any)printf(" -"); }
#define CASE(name) printf("\n" name ":"); q.n=0; now=1000
int main(void) {
 CASE("the app first"); phone(APP); ask("app",APP,7); answers(); now+=400; answers(); knows(APP,7); answers(); ask("again",APP,7); answers();
 CASE("another first"); phone(APP); ask("other",OTHER,7); ask("app",APP,7); knows(APP,7); ask("other",OTHER,7); answers();
 CASE("before the app is there"); phone(0); child=0; ask("other",OTHER,7); child=1; ask("job",HOST+1,7); ask("app",APP,7); answers(); phone(APP); answers(); knows(APP,7); answers();
 CASE("a new app in the old one's place"); phone(APP); knows(APP,7); h.is_known=0; h.ended=1; ask("old",APP,7); phone(0); ask("new",OTHER,9); answers(); now+=400; answers(); phone(OTHER); answers(); knows(OTHER,9); answers();
 CASE("everybody at once"); phone(0); child=0; for(int i=0;i<100;i++){ unsigned w[8]; words(w,1000+i,7); if(touch_answer(w,child,&h,0)!=TOUCH_NO)printf(" kept"); } child=1; ask("app",APP,7); printf(" n=%u",q.n); phone(APP); knows(APP,7); answers();
 CASE("a second app"); phone(APP); knows(APP,7); ask("second",OTHER,9); answers();
 CASE("the host itself"); phone(0); ask("host",HOST,7); phone(APP); ask("host",HOST,7); knows(APP,7); ask("host",HOST,7);
 CASE("no kernel word"); phone(APP); ask("app",APP,0); ask("nobody",0,7); ask("first",1,7);
 CASE("never the app"); phone(APP); ask("app",APP,7); now+=TOUCH_WAIT_MS-1; answers(); ask("other",OTHER,7); now++; answers(); answers();
 CASE("known too late"); phone(APP); ask("app",APP,7); now+=TOUCH_WAIT_MS; answers(); knows(APP,7); ask("app",APP,7);
 CASE("one that waits holds up nobody"); phone(0); ask("job",OTHER,7); now+=2000; phone(APP); ask("app",APP,7); knows(APP,7); answers();
 CASE("the app ends"); phone(APP); ask("app",APP,7); h.ended=1; answers(); ask("app",APP,7);
 CASE("its word withdrawn"); phone(APP); ask("app",APP,7); h.ended=1; answers(); ask("app",APP,7);
 CASE("its number again"); phone(APP); ask("old",APP,7); knows(APP,8); answers(); ask("old",APP,7); ask("new",APP,8);
 CASE("the next app"); phone(APP); ask("old",APP,7); phone(0); phone(OTHER); ask("new",OTHER,9); answers(); knows(OTHER,9); answers();
 CASE("many"); phone(APP); int kept=0; for(int i=0;i<TOUCH_ASKERS+3;i++){ unsigned w[8]; words(w,APP,7); kept+=touch_asker_add(&q,(unsigned)i+1,w,now); }
 knows(APP,7); struct touch_asker a; unsigned in_order=1,n=0; while(touch_asker_next(&q,&h,now,&a)==TOUCH_YES)in_order&=a.reply==++n; printf(" kept=%d answered=%u in-order=%u",kept,n,in_order);
 printf("\n"); return 0;
}
'''

WORD = r'''
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <unistd.h>
static _Atomic long uis_actual_child=200;
CODE
static void see(const char *what) { char b[32]=""; int fd=open(TOUCH_REFUSED,O_RDONLY); long n=fd<0?0:read(fd,b,31); if(fd>=0)close(fd); if(n>0)b[n-1]=0; printf("%s:%s ",what,n>0?b:"-"); }
int main(void) { touch_word(300,0); see("stranger"); touch_word(200,0); see("no"); touch_word(200,1); see("yes"); touch_word(200,0); see("no");
 touch_word_new_app(); see("next"); touch_word(200,0); see("no"); touch_word_new_app(); see("next"); printf("\n"); return 0; }
'''


class TouchAsker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.said = dict(line.split(':', 1) for line in run_c(ASK) if line)

    def test_the_app_that_asks_too_early_is_answered_when_it_is_known(self):
        self.assertEqual(self.said['the app first'], ' app=waits - - 200:yes@400 again=yes -')

    def test_another_process_gets_nothing_before_and_after_the_app_is_known(self):
        self.assertEqual(self.said['another first'], ' other=no app=waits other=no 200:yes@0')

    def test_while_nobody_knows_which_process_the_app_is_only_the_right_one_gets_it(self):
        self.assertEqual(self.said['before the app is there'], ' other=no job=waits app=waits - 101:no@0 200:yes@0')

    def test_an_app_started_in_the_place_of_another_waits_from_its_first_moment(self):
        """The host may note its number later than it asks; neither the old app's end nor its number is held against it."""
        self.assertEqual(self.said["a new app in the old one's place"], ' old=no new=waits - - - 300:yes@400')

    def test_a_phone_full_of_others_that_ask_leaves_the_app_its_place(self):
        self.assertEqual(self.said['everybody at once'], ' app=waits n=1 200:yes@0')

    def test_a_second_app_and_an_extension_get_nothing(self):
        """An extension of the app is a process of its own with a number of its own, as a second app is."""
        self.assertEqual(self.said['a second app'], ' second=no -')

    def test_the_host_itself_and_a_question_without_the_kernels_word_get_nothing(self):
        self.assertEqual(self.said['the host itself'], ' host=no host=no host=no')
        self.assertEqual(self.said['no kernel word'], ' app=no nobody=no first=no')

    def test_a_process_that_never_becomes_the_app_is_refused_and_holds_up_nobody(self):
        self.assertEqual(self.said['never the app'], ' app=waits - other=no 200:no@5000 -')
        self.assertEqual(self.said['known too late'], ' app=waits 200:no@5000 app=yes')
        self.assertEqual(self.said['one that waits holds up nobody'], ' job=waits app=waits 300:no@2000 200:yes@0')

    def test_an_app_that_ended_and_one_with_its_number_get_nothing(self):
        self.assertEqual(self.said['the app ends'], ' app=waits 200:no@0 app=no')
        self.assertEqual(self.said['its word withdrawn'], ' app=waits 200:no@0 app=no')
        self.assertEqual(self.said['its number again'], ' old=waits 200:no@0 old=no new=yes')
        self.assertEqual(self.said['the next app'], ' old=waits new=waits 200:no@0 300:yes@0')

    def test_a_full_list_is_answered_in_order(self):
        self.assertEqual(self.said['many'], ' kept=16 answered=16 in-order=1')

    def test_the_host_goes_by_it(self):
        """The yes is the app's whole word from the kernel, as before; the thread that takes the questions never waits."""
        branch = DISPLAY[DISPLAY.index('if(!error&&decoded&&!strcmp(request.name,"com.apple.iohideventsystem")) {'):]
        branch = branch[:branch.index('#endif')]
        self.assertIn('memcmp(&expected,&trailer.msgh_audit,sizeof(expected))', branch)
        self.assertIn('if(said==TOUCH_WAIT){ raw.h.msgh_remote_port=MACH_PORT_NULL; mach_msg_destroy(&raw.h); continue; }', branch)
        self.assertIn('if(said==TOUCH_NO){ error=45;', branch)
        self.assertNotRegex(branch, r'sleep|cond_wait')
        now = function(DISPLAY, 'static void touch_host_now(')
        self.assertIn('if(!uis_read_owned_child_audit(NULL,&known)){ h->is_known=1;', now)
        self.assertIn('int error=service?0:45;', function(DISPLAY, 'static void *touch_main('))

    def test_the_host_keeps_only_its_own_child_while_the_number_is_not_noted(self):
        asked = function(DISPLAY, 'static enum touch_answer touch_asked(')
        self.assertIn('touch_answer(asker->val,h.app>0||touch_own_child((long)asker->val[5]),&h,0)', asked)
        self.assertIn('pid_chain(pid,up,2)==2&&up[1]==(long)getpid()&&!uis_sender_is_hosted_job(pid)', function(DISPLAY, 'static int touch_own_child('))

    def test_a_new_app_is_started_only_when_the_old_ones_end_is_forgotten(self):
        """Its question cannot meet the old number or the old end: both are gone before the process exists, and the number is noted after."""
        gone = function(DISPLAY, 'int linux_display_child_replaced(')
        self.assertLess(gone.index('atomic_store_explicit(&uis_actual_child,0'), gone.index('IOHID_LEASE_STORE(uis_audit_state,0'))
        loop = function((HERE / 'launcher.c').read_text(), 'static int app_child_wait_loop(')
        self.assertLess(loop.index('linux_display_child_replaced(child,cycle)'), loop.index('linux_display_spawn_child(mldr,child_argv,"/frames/client-pid.txt",1)'))
        self.assertIn('if(publish)linux_display_publish_child(child);', (HERE / 'linux_child.c').read_text())
        self.assertNotIn('uis_child_alive', function(DISPLAY, 'static void touch_host_now('))

    def test_one_yes_takes_the_word_of_a_refusal_away_and_no_later_no_brings_it_back(self):
        """What frostline_runs.py deaf_app reads. Two questions can be answered by two threads, in any order."""
        start = DISPLAY.index('#define TOUCH_REFUSED'); code = DISPLAY[start:DISPLAY.index('/* Questions for the touch service', start)]
        with tempfile.TemporaryDirectory() as d:
            said = run_c(WORD.replace('CODE', code.replace('"/frames/touch-refused.txt"', '"%s/word"' % d).replace('#endif\n#ifdef ARM_IOHID_TRANSPORT\n', '')))
        self.assertEqual(said[0].split(), ['stranger:-', 'no:200', 'yes:-', 'no:-', 'next:-', 'no:200', 'next:-'])
        self.assertIn('touch_word_new_app();', function(DISPLAY, 'void linux_display_publish_child(long child) {'))
        answers = function(DISPLAY, 'static void *touch_main(')
        self.assertLess(answers.index('touch_word((long)a.words[5],!error);'), answers.index('xpc_pipe_routine_reply(reply)'))
        self.assertIn('} else touch_word((long)trailer.msgh_audit.val[5],1);', DISPLAY)


if __name__ == '__main__':
    unittest.main()
