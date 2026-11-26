"""Which web inputs the observer treats as secure (DJ friction B19 review, card fields; #1629 review).

The rule is JavaScript inside runtime/demoapp-launch/text_input.m, one macro (WEB_SECURE_DEFS) shared by the tree walker, which masks
the field in the tree, and by WEB_FOCUS_JS, which `type` and `query` ask about the focused field so the result does not carry the
digits either. This runs those very definitions under node against fake inputs: the autocomplete path (cc-*, one-time-code), the
password path, the name/id path (long tokens without a leading boundary, short tokens whole, a bare expiry only next to another
card field) and the fields that must stay readable; then the focus script on fake documents (plain, secure, frames, shadow roots,
no focus). The device check (ui-tree: web content in cross-origin iframes ...) covers the same rule on a real page.
"""

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

NODE = shutil.which("node")
SOURCE = (
    Path(__file__).resolve().parents[4]
    / "runtime"
    / "demoapp-launch"
    / "text_input.m"
)


def c_strings(text: str) -> str:
    """The C string literals of `text`, concatenated and unescaped (only \\\\ and \\" occur in these scripts)."""
    return "".join(
        json.loads('"' + body + '"')
        for body in re.findall(r'@?"((?:[^"\\]|\\.)*)"', text)
    )


def macro_definitions() -> str:
    """WEB_SECURE_DEFS as JavaScript."""
    lines = SOURCE.read_text().splitlines()
    start = next(
        i for i, ln in enumerate(lines) if ln.startswith("#define WEB_SECURE_DEFS")
    )
    body = []
    for ln in lines[start + 1 :]:
        body.append(ln.rstrip(" \\"))
        if not ln.rstrip().endswith("\\"):
            break
    return c_strings("\n".join(body))


def focus_script() -> str:
    """WEB_FOCUS_JS as JavaScript, with the macro in place."""
    text = SOURCE.read_text()
    m = re.search(r"WEB_FOCUS_JS =\n(.*?\}\)\(\)\";)", text, re.S)
    assert m, "WEB_FOCUS_JS changed shape: update this test"
    return c_strings(
        m.group(1).replace(
            "WEB_SECURE_DEFS",
            '"' + macro_definitions().replace("\\", "\\\\").replace('"', '\\"') + '"',
        )
    )


@unittest.skipUnless(
    NODE and SOURCE.exists(),
    "needs node and runtime/demoapp-launch/text_input.m (absent from a stack-only copy)",
)
class SecureFieldRule(unittest.TestCase):
    def verdicts(self, cases: list[dict]) -> list[bool]:
        script = (
            macro_definitions()
            + "\nvar cases="
            + json.dumps(cases)
            + ";\nfunction fake(c){return {tagName:c.tag||'INPUT',type:c.type||'text',id:c.id||'',"
            + "getAttribute:function(k){return k==='autocomplete'?(c.autocomplete||''):k==='name'?(c.name||''):''}};}\n"
            + "console.log(JSON.stringify(cases.map(function(c){var e=fake(c),sib=(c.siblings||[]).map(fake);"
            + "var q=function(){return sib;};e.form=c.form?{querySelectorAll:q}:null;e.closest=function(){return null;};"
            + "e.ownerDocument={querySelectorAll:q};return !!websecure(e);})));"
        )
        out = subprocess.run(
            [str(NODE), "-e", script],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        return json.loads(out.stdout)

    def test_walker_and_focus_script_use_the_shared_rule(self) -> None:
        text = SOURCE.read_text()
        self.assertIn("if(websecure(e)){d.secure=true;", text)
        self.assertEqual(text.count("\nWEB_SECURE_DEFS\n"), 1)  # the walker
        self.assertIn('@"(function(){" WEB_SECURE_DEFS', text)  # the focus script
        self.assertNotIn("var SECN=", text)  # the old rule is gone

    def test_autocomplete_path(self) -> None:
        cases = [
            {"autocomplete": a}
            for a in (
                "cc-number",
                "cc-csc",
                "billing cc-csc",
                "cc-exp",
                "cc-exp-month",
                "shipping cc-name",
                "one-time-code",
            )
        ]
        self.assertEqual(self.verdicts(cases), [True] * len(cases))

    def test_password_path(self) -> None:
        self.assertEqual(
            self.verdicts([{"type": "password"}, {"type": "PASSWORD", "name": "x"}]),
            [True, True],
        )

    def test_name_and_id_path(self) -> None:
        names = [
            {"name": "cardnumber"},
            {"name": "card-number"},
            {"name": "card_number"},
            {"name": "card_no"},
            {"name": "cardNum"},
            {"name": "ccnum"},
            {"name": "cc_number"},
            {"name": "cc-csc"},
            {"name": "cvc"},
            {"name": "cvv2"},
            {"name": "csc"},
            {"name": "securityCode"},
            {"name": "security-code"},
            {"id": "cardCvc"},
            {"id": "stripe-cardnumber"},
            {"name": "x", "id": "billing_cvv"},
        ]
        self.assertEqual(self.verdicts(names), [True] * len(names))

    def test_review_misses_are_masked(self) -> None:
        """#1629 review item 1: long tokens without a leading boundary, trailing digits and separators, the short tokens."""
        names = [
            {"name": n}
            for n in (
                "cardcvc",
                "cardcvv",
                "card_code",
                "cardCode",
                "x_card_code",
                "pan",
                "ccv",
                "cvn",
                "cc_cid",
                "creditcardnumber",
                "cardnumber1",
                "card.number",
                "ccexp",
                "ccmonth",
                "cardexpirymonth",
                "billingCardNumber",
                "card:number",
                "credit_card",
                "cvc2",
                "cid",
                "cardexp",
                "card-expiry",
                "billingcardnumber",
                "paymentcardcvc",
                "mycreditcardnumber",
            )
        ]
        self.assertEqual(self.verdicts(names), [True] * len(names))

    def test_bare_expiry_needs_a_card_field_beside_it(self) -> None:
        """#1629 review item 2: masked in a card form (form or document), readable elsewhere."""
        card = [{"name": "cardnumber"}]
        by_autocomplete = [{"autocomplete": "cc-number", "name": "x"}]
        bare = (
            "exp",
            "exp-date",
            "expiry",
            "expiration_date",
            "exp_month",
            "expYear",
            "expMonth",
        )
        in_card_form = [{"name": n, "siblings": card, "form": True} for n in bare]
        in_card_document = [{"name": n, "siblings": by_autocomplete} for n in bare]
        in_card_id = [{"id": "expMonth", "siblings": [{"id": "cardCvc"}]}]
        for cases in (in_card_form, in_card_document, in_card_id):
            self.assertEqual(self.verdicts(cases), [True] * len(cases), cases)
        alone = [{"name": n} for n in bare]
        self.assertEqual(self.verdicts(alone), [False] * len(alone))
        other_fields = [
            {
                "name": "passport_expiry",
                "siblings": [{"name": "email"}, {"name": "coupon"}],
                "form": True,
            }
        ]
        self.assertEqual(self.verdicts(other_fields), [False])

    def test_fields_that_stay_readable(self) -> None:
        names = [
            {"name": "coupon"},
            {"name": "discount-code"},
            {"name": "cardholder"},
            {"name": "card-name"},
            {"name": "cscope"},
            {"name": "accessory"},
            {"name": "account_number"},
            {"name": "search", "id": "q"},
            {"name": "email"},
            {"name": "express"},
            {"name": "expense"},
            {"name": "experience"},
            {"name": "passport_expiry"},
            {"name": "license_expiry"},
            {"name": "token_expiry"},
            {"name": "company"},
            {"name": "span"},
            {"name": "postal"},
            {"autocomplete": "email"},
            {"autocomplete": "name"},
            {"autocomplete": "off"},
            {"autocomplete": "street-address"},
            {},
        ]
        self.assertEqual(self.verdicts(names), [False] * len(names))


@unittest.skipUnless(
    NODE and SOURCE.exists(),
    "needs node and runtime/demoapp-launch/text_input.m (absent from a stack-only copy)",
)
class FocusScript(unittest.TestCase):
    """WEB_FOCUS_JS: what `type` asks the page about the focused field (#1629 review item 3)."""

    def answer(self, document: str) -> dict:
        """Run the focus script against `document`, a JavaScript expression for a fake document."""
        script = (
            "function el(o){var a=o.attrs||{};o.getAttribute=function(k){return a[k]||''};o.tagName=o.tag||'INPUT';o.type=o.type||'text';"
            "o.id=o.id||'';o.closest=function(){return null};o.querySelectorAll=function(){return []};return o;}\n"
            "var document=" + document + ";\n"
            "document.querySelectorAll=document.querySelectorAll||function(){return []};\n"
            "var r=" + focus_script() + "\nconsole.log(r);"
        )
        out = subprocess.run(
            [str(NODE), "-e", script],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        return json.loads(out.stdout)

    def test_the_answers(self) -> None:
        cases = {
            "plain": (
                "{hasFocus:function(){return true},activeElement:el({attrs:{name:'coupon'}})}",
                "plain",
            ),
            "name rule": (
                "{hasFocus:function(){return true},activeElement:el({attrs:{name:'cardnumber'}})}",
                "secure",
            ),
            "id rule": (
                "{hasFocus:function(){return true},activeElement:el({id:'cardCvc',attrs:{}})}",
                "secure",
            ),
            "autocomplete": (
                "{hasFocus:function(){return true},activeElement:el({attrs:{autocomplete:'cc-exp'}})}",
                "secure",
            ),
            "password": (
                "{hasFocus:function(){return true},activeElement:el({type:'password'})}",
                "secure",
            ),
            "no focus": (
                "{hasFocus:function(){return false},activeElement:null}",
                "unknown",
            ),
            "not an input": (
                "{hasFocus:function(){return true},activeElement:el({tag:'DIV'})}",
                "unknown",
            ),
            "same-origin frame": (
                "{hasFocus:function(){return true},activeElement:el({tag:'IFRAME',contentDocument:{activeElement:el({attrs:{name:'cvc'}})}})}",
                "secure",
            ),
            "cross-origin frame": (
                "{hasFocus:function(){return true},activeElement:el({tag:'IFRAME',contentDocument:null})}",
                "frame",
            ),
            "frame that throws": (
                "{hasFocus:function(){return true},activeElement:el({tag:'IFRAME',get contentDocument(){throw new Error('x')}})}",
                "frame",
            ),
            "shadow root": (
                "{hasFocus:function(){return true},activeElement:el({tag:'DIV',shadowRoot:{activeElement:el({attrs:{name:'cardnumber'}})}})}",
                "secure",
            ),
        }
        for label, (document, want) in cases.items():
            with self.subTest(label):
                self.assertEqual(self.answer(document)["r"], want)

    def test_a_bare_expiry_uses_the_form_beside_it(self) -> None:
        card = "{attrs:{name:'cardnumber'}}"
        in_form = (
            "{hasFocus:function(){return true},activeElement:el({id:'x',attrs:{name:'exp-date'},"
            "form:{querySelectorAll:function(){return [el(" + card + ")]}}})}"
        )
        alone = "{hasFocus:function(){return true},activeElement:el({attrs:{name:'passport_expiry'}})}"
        self.assertEqual(self.answer(in_form)["r"], "secure")
        self.assertEqual(self.answer(alone)["r"], "plain")


class TypeResultIsFailClosed(unittest.TestCase):
    """The native half, as source text (it needs a device to run): see the device check for the behaviour."""

    @unittest.skipUnless(SOURCE.exists(), "needs runtime/demoapp-launch/text_input.m")
    def test_text_of_hides_a_web_input_that_was_not_proved_plain(self) -> None:
        text = SOURCE.read_text()
        body = re.search(
            r"static NSString \*text_of\(UIResponder \*responder\) \{(.*?)\n\}",
            text,
            re.S,
        )
        assert body, "text_of changed shape: update this test"
        self.assertIn(
            "ti_is_web_input(responder) ? (ti_web_secure != 0 || secure_input(responder))",
            body.group(1),
        )
        self.assertIn("static int ti_web_secure = -1;", text)  # not asked = secure
        self.assertIn(
            'result[@"web_input"] = ti_web_secure < 0 ? @"unasked"', text
        )  # the decision is visible, as a word

    @unittest.skipUnless(SOURCE.exists(), "needs runtime/demoapp-launch/text_input.m")
    def test_every_text_verb_asks_the_page_first(self) -> None:
        text = SOURCE.read_text()
        wrapper = re.search(r"static void run_command\(int n.*?\n\}\n", text, re.S)
        assert wrapper, "run_command changed shape: update this test"
        for verb in ("type", "query", "backspace", "clear", "return"):
            self.assertIn(f'[verb isEqualToString:@"{verb}"]', wrapper.group(0))
        self.assertIn("web_focus_secure(", wrapper.group(0))
        self.assertIn("ti_web_secure = secure ? 1 : 0;", wrapper.group(0))
        # a budget, a missing frame API, a script error and a disagreement all answer "secure"
        focus = re.search(r"static void web_focus_secure.*?\n\}\n", text, re.S)
        assert focus, "web_focus_secure changed shape: update this test"
        self.assertGreaterEqual(focus.group(0).count("finish(YES)"), 5)
        self.assertIn("finish(!(plain == 1 && other == 0))", focus.group(0))


if __name__ == "__main__":
    unittest.main()
