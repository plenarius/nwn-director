"""Tests for the freeze watch (no game, server or client needed).

    python3 -m unittest discover tests
"""
import argparse
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import director as d  # noqa: E402


class Freeze(unittest.TestCase):
    """FreezeWatch.look against made-up pulses, a poll every 2 s."""

    def looks(self, pulses, limit=60, seconds=2.0):
        """The first look (from 1) that found the client frozen and why, or None."""
        proc = mock.Mock(pid=1, poll=lambda: None)
        watch = d.FreezeWatch(lambda: proc, limit, None)
        with mock.patch.object(d, 'client_process', return_value=1), \
                mock.patch.object(d, 'client_pulse', side_effect=pulses):
            for i in range(len(pulses)):
                why = watch.look(seconds)
                if why:
                    return i + 1, why
        return None

    def test_a_drawing_or_loading_client_is_left_alone(self):
        self.assertIsNone(self.looks([(i * 30, i * 100) for i in range(200)]))
        # Slow: the main thread moves once every 40 s.
        self.assertIsNone(self.looks([(i // 20, i * 100) for i in range(200)]))

    def test_stopped(self):
        n, why = self.looks([(500, 900)] * 50)
        self.assertEqual(n, 31)     # 60 s after the first look
        self.assertIn('using no CPU', why)

    def test_a_loop(self):
        n, why = self.looks([(500, i * 200) for i in range(50)])
        self.assertIn('caught in a loop', why)

    def test_a_client_that_cant_be_read_is_left_alone(self):
        self.assertIsNone(self.looks([None] * 100))

    def test_a_suspended_machine_doesnt_count(self):
        self.assertIsNone(self.looks([(500, 900)] * 10, seconds=3600))

    def test_a_new_client_starts_afresh(self):
        a, b = mock.Mock(pid=1, poll=lambda: None), mock.Mock(pid=2, poll=lambda: None)
        procs = [a] * 20 + [b] * 20
        watch = d.FreezeWatch(lambda: procs.pop(0), 60, None)
        with mock.patch.object(d, 'client_process', return_value=1), \
                mock.patch.object(d, 'client_pulse', return_value=(5, 5)):
            self.assertEqual([watch.look(2.0) for _ in range(40)], [None] * 40)


class FreezeReal(unittest.TestCase):
    """The watch on real processes named as the client is."""

    def start(self, code):
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t, True)
        exe = os.path.join(t, d.CLIENT_NAME)
        os.symlink(sys.executable, exe)
        proc = subprocess.Popen([exe, '-S', '-c', code])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        end = time.time() + 20
        while d.client_process(proc) is None and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(d.client_process(proc), proc.pid)
        return proc

    def frozen(self, proc, seconds):
        """Whether ClientFrozen cut a wait in the main thread short, with a limit of 1 s."""
        self.addCleanup(signal.signal, signal.SIGUSR1, signal.getsignal(signal.SIGUSR1))
        with mock.patch.object(d, 'FROZEN_POLL', 0.2):
            watch = d.freeze_watch(lambda: proc, 1.0)
            try:
                threading.Event().wait(seconds)
                return False
            except d.ClientFrozen:
                return True
            finally:
                watch.stop()

    def test_a_working_client(self):
        self.assertFalse(self.frozen(self.start('import time\nwhile True: time.sleep(0.05)'), 3))

    def test_stopped(self):
        proc = self.start('import time\nwhile True: time.sleep(0.05)')
        proc.send_signal(signal.SIGSTOP)
        self.assertTrue(self.frozen(proc, 20))
        d.stop_process(proc)        # a stopped process is killed too
        self.assertIsNotNone(proc.poll())

    def test_no_limit_no_watch(self):
        self.assertIsNone(d.freeze_watch(lambda: None, 0))


class TwiceIfFrozen(unittest.TestCase):
    def run_it(self, froze):
        """froze: whether each try froze. Returns the client folders the tries were given and out."""
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        seen = []

        def once(args):
            seen.append(args.client_dir)
            args.client_dir = 'made for this try'
            with open(os.path.join(out, 'client.log'), 'w') as f:
                f.write(f'try {len(seen)}')
            if froze[len(seen) - 1]:
                raise d.ClientFrozen('the game client froze in area lakeshore')
        with mock.patch.object(d, 'log'):
            d.twice_if_frozen(once, argparse.Namespace(client_dir=None), out)
        return seen, out

    def test_no_freeze_one_try(self):
        seen, out = self.run_it([False])
        self.assertEqual(seen, [None])
        self.assertEqual(os.listdir(out), ['client.log'])

    def test_a_freeze_is_tried_again_and_its_files_kept(self):
        seen, out = self.run_it([True, False])
        self.assertEqual(seen, [None, None])
        for path, text in (('client.log', 'try 2'), ('first-try/client.log', 'try 1')):
            with open(os.path.join(out, path)) as f:
                self.assertEqual(f.read(), text)

    def test_twice_ends_with_the_area(self):
        with self.assertRaises(SystemExit) as e:
            self.run_it([True, True])
        self.assertIn('lakeshore', e.exception.code)     # a message: exit status 1


class FrozenReport(unittest.TestCase):
    def test_area_and_last_lines_without_the_key(self):
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t, True)
        os.makedirs(os.path.join(t, 'logs'))
        with open(os.path.join(t, 'logs', 'nwengineLog.txt'), 'w') as f:
            f.write('one\nkey AAAAA-BBBBB-CCCCC-DDDDD refused\n\n')
        slog = d.ServerLog.__new__(d.ServerLog)
        slog.queue = d.queue.Queue()
        slog.queue.put('[x] DIRECTOR: SHOT lake-1-2 in lakeshore')
        slog.next(1)
        said = d.frozen_report('it stands still', slog, t)
        for part in ('area lakeshore', 'lake-1-2', 'it stands still', 'key <key> refused'):
            self.assertIn(part, said)
        self.assertNotIn('BBBBB', said)


if __name__ == '__main__':
    unittest.main()
