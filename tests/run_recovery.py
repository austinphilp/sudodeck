#!/usr/bin/env python3
"""Runs left "running" by a SudoDeck process that died are recovered, never silently rerun.

Every test uses a disposable queue and harmless fixtures; none touches the user's queue.
"""
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest

APP = pathlib.Path(__file__).resolve().parents[1] / "sudodeck.py"
# Appends to $1 on every execution. The first execution also writes its PID to $2 and
# then waits, so a test can kill the launcher while the script is running.
FIXTURE = '''#!/bin/sh
echo ran >> "$1"
if [ ! -e "$2" ]; then echo $$ > "$2"; exec sleep 60; fi
echo fixture-finished
'''


def wait_until(condition, timeout=10):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError("condition not met in time")
        time.sleep(0.05)


def gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


class RunRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="sudodeck-recovery-test-")
        self.addCleanup(temporary.cleanup)
        self.work = pathlib.Path(temporary.name)
        self.queue = self.work / "queue"
        self.marker, self.pid_file = self.work / "executions", self.work / "script.pid"
        self.environment = {key: value for key, value in os.environ.items()
                            if not key.startswith(("SUDODECK_", "SCRIPTDECK_"))}
        self.environment.update(SUDODECK_HOME=str(self.queue), SUDODECK_CONFIG=str(self.work / "config.json"),
                                TERM="dumb", NO_COLOR="1")
        source = self.work / "fixture.sh"
        source.write_text(FIXTURE)
        source.chmod(0o700)
        self.item_id = self.cli("add", str(source), "--title", "Recovery fixture", "--summary", "x",
                                "--affects", "Temporary test files", "--risks", "None",
                                "--arg", str(self.marker), "--arg", str(self.pid_file)).stdout.strip()

    def cli(self, *arguments, input=None):
        result = subprocess.run([sys.executable, str(APP), *arguments], env=self.environment, input=input,
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def records(self):
        return [json.loads(path.read_text()) for path in (self.queue / "runs" / self.item_id).glob("*/result.json")]

    def only_record(self):
        records = self.records()
        self.assertEqual(len(records), 1)
        return records[0]

    def executions(self):
        return self.marker.read_text().count("ran\n")

    def kill_launcher_mid_run(self):
        """SIGKILL a review while its script runs, as a crash or kill -9 would; return the script's PID."""
        review = subprocess.Popen([sys.executable, str(APP), "review"], env=self.environment, stdin=subprocess.PIPE,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: review.poll() is None and review.kill())
        review.stdin.write(b"r\n"); review.stdin.flush()
        wait_until(lambda: self.pid_file.exists() and self.pid_file.read_text().strip()
                   and self.records() and "pid" in self.records()[0])
        pid = int(self.pid_file.read_text())
        self.addCleanup(lambda: gone(pid) or os.kill(pid, signal.SIGKILL))
        review.kill(); review.wait()
        review.stdin.close()
        return pid

    def test_orphaned_script_still_running_blocks_run_until_abandoned(self):
        pid = self.kill_launcher_mid_run()
        self.assertFalse(gone(pid))

        result = self.cli("review", input="r\nq\n")
        self.assertIn(f"still running as process {pid}", result.stdout)
        self.assertIn("Run unchanged.", result.stdout)
        self.assertEqual(self.only_record()["status"], "running")

        result = self.cli("review", input="r\nABANDON\nq\n")
        self.assertIn("Recorded as aborted", result.stdout)
        record = self.only_record()
        self.assertEqual(record["status"], "aborted")
        self.assertIn(f"process {pid} still appeared to be running", record["reason"])
        self.assertFalse(gone(pid), "abandoning a run must not stop its process")

        os.kill(pid, signal.SIGKILL)
        wait_until(lambda: gone(pid))
        result = self.cli("review", input="r\nRUN AGAIN\n")
        self.assertIn("fixture-finished", result.stdout)
        self.assertEqual(self.executions(), 2)
        statuses = [run["status"] for run in json.loads(self.cli("history", self.item_id).stdout)["items"][0]["runs"]]
        self.assertEqual(statuses, ["aborted", "succeeded"])

    def test_dead_launcher_and_script_are_recovered_as_aborted_and_need_confirmation(self):
        # A closed terminal or kill -9 of both: nothing is left to record the result.
        pid = self.kill_launcher_mid_run()
        os.kill(pid, signal.SIGKILL)
        wait_until(lambda: gone(pid))

        result = self.cli("review", input="r\nyes\n")
        self.assertIn("Recorded as aborted", result.stdout)
        self.assertIn("PENDING RETRY (last ABORTED, outcome unknown)", result.stdout)
        self.assertIn("Run cancelled; nothing ran.", result.stdout)
        record = self.only_record()
        self.assertEqual(record["status"], "aborted")
        self.assertIn("SudoDeck exited before recording", record["reason"])
        self.assertIn("ended_at", record)
        self.assertEqual(self.executions(), 1)
        self.assertIn(self.item_id, self.cli("list").stdout)

    def test_closed_stdin_log_write_failure_is_aborted_without_hanging(self):
        # A failed log write used to kill the copy thread silently: the run was recorded
        # as succeeded, and output larger than the pipe buffer then blocked review forever.
        self.cli("review", input="d\n\n")  # Deny the waiting fixture so review runs only this one.
        source = self.work / "noisy.sh"
        source.write_text("#!/bin/sh\nyes x | head -c 300000\necho noisy-done\n")
        source.chmod(0o700)
        noisy_id = self.cli("add", str(source), "--title", "Noisy fixture", "--summary", "x",
                            "--affects", "Temporary test files", "--risks", "None").stdout.strip()
        launcher = """import errno, pathlib, runpy, sys
original = pathlib.Path.open
class FailingLog:
    def __init__(self, handle): self.handle = handle
    def __enter__(self): return self
    def __exit__(self, *args): return self.handle.__exit__(*args)
    def write(self, chunk): raise OSError(errno.ENOSPC, 'fixture log device full')
    def flush(self): self.handle.flush()
def patched(path, *args, **kwargs):
    handle = original(path, *args, **kwargs)
    return FailingLog(handle) if path.name == 'stdout.log' and args == ('wb',) else handle
pathlib.Path.open = patched
sys.argv = [%r, 'review']
runpy.run_path(%r, run_name='__main__')
""" % (str(APP), str(APP))
        result = subprocess.run([sys.executable, "-c", launcher], env=self.environment, input="r\n",
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("noisy-done", result.stdout)
        records = [json.loads(path.read_text()) for path in (self.queue / "runs" / noisy_id).glob("*/result.json")]
        self.assertEqual([record["status"] for record in records], ["aborted"])
        self.assertIn("fixture log device full", records[0]["reason"])
        self.assertIn(noisy_id, self.cli("list").stdout)

    def test_legacy_running_record_without_pid_is_recovered(self):
        # The shape older SudoDeck versions left behind when Popen raised: no PID, empty logs.
        run_dir = self.queue / "runs" / self.item_id / "20261214T165605Z-dff4a1"
        run_dir.mkdir(mode=0o700, parents=True)
        sha256 = json.loads(self.cli("history", self.item_id).stdout)["items"][0]["sha256"]
        for log in ("stdout.log", "stderr.log"):
            (run_dir / log).touch()
        (run_dir / "result.json").write_text(json.dumps({
            "exit_code": None, "gid": os.getgid(), "id": run_dir.name, "sha256": sha256,
            "started_at": "2026-12-14T16:56:05+00:00", "status": "running", "stdin_mode": "closed",
            "stderr": str(run_dir / "stderr.log"), "stdout": str(run_dir / "stdout.log"), "uid": os.getuid()}))
        (run_dir / "result.json").chmod(0o600)
        self.pid_file.write_text("not the first execution")

        result = self.cli("review", input="r\nRUN AGAIN\n")
        self.assertIn("Recorded as aborted", result.stdout)
        self.assertIn("Type RUN AGAIN", result.stdout)
        self.assertIn("fixture-finished", result.stdout)
        self.assertEqual(self.executions(), 1)
        statuses = sorted(record["status"] for record in self.records())
        self.assertEqual(statuses, ["aborted", "succeeded"])
        self.assertNotIn(self.item_id, self.cli("list").stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
