#!/usr/bin/env python3
"""Optional Orca notifications: who gets told what, and that delivery never breaks SudoDeck.

Every test uses a disposable queue, a disposable config and a fake `orca` CLI that records its
arguments, input and environment; nothing reaches a real Orca install.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

APP = pathlib.Path(__file__).resolve().parents[1] / "sudodeck.py"
# Records one JSON line per call; exits 1 when the target matches $FAKE_ORCA_FAIL (a substring).
FAKE_ORCA = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
to = args[args.index("--to") + 1]
with open(os.environ.get("FAKE_ORCA_LOG", "/dev/null"), "a") as log:
    log.write(json.dumps({"args": args, "stdin": sys.stdin.read(),
                          "session_env": "ORCA_AGENT_SESSION_ID" in os.environ}) + "\n")
fail = os.environ.get("FAKE_ORCA_FAIL", "")
sys.exit(1 if fail and fail in to else 0)
'''
SCRIPT = "#!/bin/sh\necho SECRET-SCRIPT-OUTPUT\n"


def wait_until(condition, timeout=15):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError("condition not met in time")
        time.sleep(0.05)


class OrcaNotifications(unittest.TestCase):
    def setUp(self):
        self.work = pathlib.Path(tempfile.mkdtemp())
        self.home = self.work / "queue"
        self.config = self.work / "config.json"
        self.log = self.work / "orca-calls.jsonl"
        # The fake CLI reads these from its own environment file, because SudoDeck calls the
        # CLI with a clean environment (FAKE_* variables would be dropped).
        self.fake = self.work / "orca"
        self.fail_file = self.work / "fail"
        self.fake.write_text(FAKE_ORCA.replace(
            'os.environ.get("FAKE_ORCA_LOG", "/dev/null")', repr(str(self.log))).replace(
            'os.environ.get("FAKE_ORCA_FAIL", "")', f'(open({str(self.fail_file)!r}).read().strip() '
            f'if os.path.exists({str(self.fail_file)!r}) else "")'))
        self.fake.chmod(0o700)
        self.script = self.work / "job.sh"
        self.script.write_text(SCRIPT)
        self.script.chmod(0o700)
        self.set_config(enabled=True, cli=str(self.fake), reviewer="bot:Reviewer", batch_seconds=0, max_attempts=2)

    def set_config(self, **orca):
        self.config.write_text(json.dumps({"orca": orca}))
        self.config.chmod(0o600)

    def sudodeck(self, *args, stdin="", session=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ORCA_")}
        env.update({"SUDODECK_HOME": str(self.home), "SUDODECK_CONFIG": str(self.config)})
        if session:
            env["ORCA_AGENT_SESSION_ID"] = session
        return subprocess.run([sys.executable, str(APP), *args], input=stdin, text=True,
                              capture_output=True, env=env, timeout=60)

    def add(self, title="Harmless job", session: "str | None" = "11111111-2222-3333-4444-555555555555"):
        done = self.sudodeck("add", str(self.script), "--title", title, "--summary", "Prints a line",
                             "--affects", "Nothing", "--risks", "None", session=session)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def wait_calls(self, count):
        wait_until(lambda: len(self.calls()) >= count)
        time.sleep(0.3)  # catch any extra, unexpected call
        return self.calls()

    @staticmethod
    def target(call):
        return call["args"][call["args"].index("--to") + 1]

    def test_added_goes_to_reviewer_and_results_go_back_to_the_queuing_session(self):
        # Queuing from an Orca session records it; the reviewer hears about the new item, and the
        # run result goes to that session, with no script body or output in any message.
        item = self.add()
        meta = json.loads((self.home / "metadata" / f"{item}.json").read_text())
        self.assertEqual(meta["queued_by"], {"orca_session_id": "11111111-2222-3333-4444-555555555555"})
        first = self.wait_calls(1)[0]
        self.assertEqual(self.target(first), "bot:Reviewer")
        self.assertIn(f"- {item} - Harmless job", first["stdin"])
        self.assertIn("untrusted data", first["stdin"])
        self.assertFalse(first["session_env"])  # the CLI never runs as the calling session
        self.assertIn("--from", first["args"])

        self.sudodeck("review", stdin="r\n")
        calls = self.wait_calls(2)
        result = calls[1]
        self.assertEqual(self.target(result), "orca_session_id:11111111-2222-3333-4444-555555555555")
        payload = json.loads(result["stdin"].split("```json\n")[1].split("\n```")[0])[0]
        self.assertEqual((payload["event"], payload["run"]["status"], payload["run"]["exit_code"]), ("ran", "succeeded", 0))
        self.assertEqual(payload["schema"], "sudodeck.orca.v1")
        for call in calls:
            self.assertNotIn("SECRET-SCRIPT-OUTPUT", call["stdin"])
            self.assertNotIn("echo", call["stdin"])

    def test_denial_reason_goes_to_the_queuing_session(self):
        # A denial notifies the originator, with the reason marked as untrusted text.
        self.add()
        self.wait_calls(1)
        self.sudodeck("review", stdin="d\nwrong host\n")
        denial = self.wait_calls(2)[1]
        self.assertIn("SudoDeck denied", denial["args"][denial["args"].index("--subject") + 1])
        self.assertIn('"denial_reason": "wrong host"', denial["stdin"])

    def test_burst_of_new_items_is_one_reviewer_message(self):
        # Items queued close together reach the reviewer as one batched message.
        self.set_config(enabled=True, cli=str(self.fake), reviewer="bot:Reviewer", batch_seconds=2)
        ids = [self.add(f"Job {n}") for n in range(3)]
        calls = self.wait_calls(1)
        self.assertEqual(len(calls), 1)
        self.assertIn("3 new", calls[0]["args"][calls[0]["args"].index("--subject") + 1])
        for item in ids:
            self.assertIn(item, calls[0]["stdin"])

    def test_failed_delivery_is_retried_then_parked_and_never_breaks_sudodeck(self):
        # With the CLI failing, `add` still succeeds; the notification is retried on the next
        # command, then moved to the failed folder and logged.
        self.fail_file.write_text("bot:Reviewer")
        item = self.add()
        self.assertTrue(item)
        wait_until(lambda: len(self.calls()) >= 1)
        self.sudodeck("list")  # leftovers trigger another delivery attempt
        wait_until(lambda: any((self.home / "orca-outbox" / "failed").glob("*.json"))
                   if (self.home / "orca-outbox" / "failed").exists() else False)
        self.assertIn("gave up on added", (self.home / "orca.log").read_text())

    def test_ended_session_falls_back_to_the_configured_recipient(self):
        # If the queuing session is gone, results go to fallback_recipient instead.
        self.set_config(enabled=True, cli=str(self.fake), reviewer=None, fallback_recipient="bot:Admin",
                        batch_seconds=0)
        self.fail_file.write_text("orca_session_id:")
        self.add()
        self.sudodeck("review", stdin="r\n")
        calls = self.wait_calls(2)
        self.assertEqual([self.target(c) for c in calls][-2:],
                         ["orca_session_id:11111111-2222-3333-4444-555555555555", "bot:Admin"])

    def test_stale_items_are_reported_once(self):
        # A pending item older than the threshold is reported to the reviewer once.
        self.set_config(enabled=True, cli=str(self.fake), reviewer="bot:Reviewer", batch_seconds=0,
                        events=["stale"], stale_after_hours=1)
        item = self.add(session=None)
        path = self.home / "metadata" / f"{item}.json"
        meta = json.loads(path.read_text())
        meta["created_at"] = "2000-01-01T00:00:00+00:00"
        path.write_text(json.dumps(meta))
        self.sudodeck("orca-deliver")
        self.sudodeck("orca-deliver")
        calls = self.calls()
        self.assertEqual(len(calls), 1)
        self.assertIn("stale threshold", calls[0]["args"][calls[0]["args"].index("--subject") + 1])

    def test_disabled_or_invalid_config_sends_nothing(self):
        # Off by default; an invalid section is logged and treated as off, and `config show` reports it.
        self.config.write_text(json.dumps({}))
        self.add()
        self.set_config(enabled=True, cli=str(self.fake), colour="red")
        self.add()
        time.sleep(1)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.home / "orca-outbox").exists())
        self.assertIn("unknown orca config keys", (self.home / "orca.log").read_text())
        self.assertEqual(self.sudodeck("config", "show").returncode, 2)


if __name__ == "__main__":
    unittest.main()
