"""Native workers retain bounded admission, fail promptly and revoke their lease."""

import sys
import threading
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.session import Lease, session
from tests.support import temporary_directory


class NativeWorkerTests(unittest.TestCase):
    def test_cancelled_pool_cannot_publish_and_commit_linearizes_before_later_cancellation(self):
        with temporary_directory() as root:
            lease = Lease(root, 1)
            runtime = Runtime(root, "Allegro_Test", lease=lease)
            destination = root / "published.txt"
            destination.write_text("previous")
            lease.cancel()
            with self.assertRaises(PlainEDAError), runtime.publication():
                destination.write_text("unexpected")
            self.assertEqual(destination.read_text(), "previous")

            lease = Lease(root, 1)
            runtime = Runtime(root, "Allegro_Test", lease=lease)
            began, release, cancelling, cancelled = (threading.Event() for _ in range(4))
            failures = []

            def publish():
                try:
                    with runtime.publication():
                        began.set()
                        if not release.wait(timeout=2):
                            raise RuntimeError("Publication release did not arrive")
                        destination.write_text("verified")
                except BaseException as error:
                    failures.append(error)

            def cancel():
                cancelling.set()
                lease.cancel()
                cancelled.set()

            publisher = threading.Thread(target=publish)
            publisher.start()
            self.assertTrue(began.wait(timeout=2))
            canceller = threading.Thread(target=cancel)
            canceller.start()
            self.assertTrue(cancelling.wait(timeout=2))
            self.assertFalse(cancelled.wait(timeout=0.02))
            release.set()
            publisher.join(timeout=2)
            canceller.join(timeout=2)
            self.assertFalse(publisher.is_alive() or canceller.is_alive())
            self.assertEqual(failures, [])
            self.assertTrue(cancelled.is_set())
            self.assertEqual(destination.read_text(), "verified")

    def test_bounded_admission_ordered_results_and_revoked_runtime(self):
        with temporary_directory() as root:
            runtime = Runtime(root, "Allegro_Test")
            guard = threading.Lock()
            active = peak = 0

            def operation(worker, value):
                nonlocal active, peak
                with session(worker.root, worker.timeout, worker.lease):
                    with guard:
                        active += 1
                        peak = max(peak, active)
                    time.sleep(0.01 * (4 - value % 4))
                    with guard:
                        active -= 1
                    return value * 2

            with (
                patch("plaineda.native.allegro.workers.session", return_value=nullcontext()),
                runtime.workers(3) as workers,
            ):
                borrowed = workers.runtime
                self.assertEqual(workers.map(operation, range(8)), tuple(range(0, 16, 2)))
                self.assertEqual(peak, 3)
                with self.assertRaises(PlainEDAError), borrowed.workers(2):
                    pass
            with (
                self.assertRaises(PlainEDAError),
                session(borrowed.root, borrowed.timeout, borrowed.lease),
            ):
                pass

    def test_failed_worker_cancels_peers_and_stops_submitting_inputs(self):
        with temporary_directory() as root:
            runtime = Runtime(root, "Allegro_Test")
            began = []
            guard = threading.Lock()
            ready = threading.Barrier(2)

            def operation(worker, value):
                with guard:
                    began.append(value)
                ready.wait(timeout=2)
                if value == 0:
                    raise PlainEDAError("TEST_FAILURE", "Fail one isolated task.")
                while not worker.lease.cancelled.wait(timeout=0.1):
                    pass
                raise PlainEDAError("CANCELLED", "Peer cancelled.")

            with (
                patch("plaineda.native.allegro.workers.session", return_value=nullcontext()),
                runtime.workers(2) as workers,
            ):
                with self.assertRaises(PlainEDAError) as caught:
                    workers.map(operation, range(100))
                self.assertEqual(caught.exception.diagnostic.code, "TEST_FAILURE")
            self.assertEqual(sorted(began), [0, 1])

    def test_invalid_worker_counts_are_rejected_before_locking(self):
        with temporary_directory() as root:
            runtime = Runtime(root, "Allegro_Test")
            for jobs in (0, 9, -1, True, 1.5):
                with (
                    self.subTest(jobs=jobs),
                    self.assertRaises(PlainEDAError),
                    runtime.workers(jobs),
                ):
                    pass


if __name__ == "__main__":
    unittest.main()
