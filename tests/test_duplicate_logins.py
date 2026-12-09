"""The same Claude email signed into two account slots (it happened: 'Main' and 'ameer.kotta@mbal.ae').
It adds no usage, so A Team flags the later slot and refuses to make it the default or give it a workspace."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402


def acct(id, email, builtin=False, loggedIn=True):
    return {"id": id, "label": id.title(), "email": email, "builtin": builtin, "loggedIn": loggedIn}


class DuplicateLoginTest(unittest.TestCase):
    def accounts(self):
        # the order the DB gives (by created); Main may not come first
        return [acct("work", "Ameer.Kotta@mbal.ae"), acct("main", "ameer.kotta@mbal.ae", builtin=True),
                acct("personal", "kottaameer@gmail.com"), acct("empty", None, loggedIn=False)]

    def test_later_slot_with_the_same_email_is_flagged_and_main_keeps_it(self):
        out = {a["id"]: a["duplicate_of"] for a in engine.mark_duplicate_logins(self.accounts())}
        self.assertEqual(out, {"main": None, "work": {"id": "main", "label": "Main"},
                               "personal": None, "empty": None})

    def test_signed_out_slots_are_never_duplicates(self):
        accts = [acct("main", "a@x.com", builtin=True), acct("b", "a@x.com", loggedIn=False)]
        self.assertIsNone(engine.mark_duplicate_logins(accts)[1]["duplicate_of"])

    def test_refused_as_default_or_for_a_workspace(self):
        with self.assertRaises(ValueError) as e:
            engine.refuse_duplicate_login(self.accounts(), "work")
        self.assertIn("same login as Main", str(e.exception))
        engine.refuse_duplicate_login(self.accounts(), "main")        # fine
        engine.refuse_duplicate_login(self.accounts(), "personal")    # fine


if __name__ == "__main__":
    unittest.main()
