"""Settings changes run on short-lived threads; releasing one before its
run() has returned used to abort the whole app (seen on every Mullvad
setting change).  Run many back to back in a child process and require a
clean exit."""
import os
import subprocess
import sys
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCRIPT = textwrap.dedent("""
    import sys
    sys.path.insert(0, %r)
    from PyQt6.QtCore import QCoreApplication, QEventLoop, QTimer
    app = QCoreApplication(sys.argv)
    from gui.mullvad_panel import JobRunner
    def wait(ms):
        loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()
    done = []
    runner = JobRunner(print)
    for _ in range(300):
        runner.run(lambda: None, done.append)
        wait(2)
    for _ in range(200):
        if len(done) == 300:
            break
        wait(10)
    print("DONE", len(done))
""") % ROOT


class JobRunnerTest(unittest.TestCase):
    def test_many_quick_jobs_do_not_abort(self):
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        r = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True,
                           text=True, timeout=120, env=env)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertIn("DONE 300", r.stdout)


if __name__ == "__main__":
    unittest.main()
