"""Regression tests for ambiguous printer outcomes and manual review."""
import sqlite3
import unittest

import outbox as queue


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.db = queue.connect(":memory:")
        self.addCleanup(self.db.close)
        queue.initialize(self.db)

    def send(self, value):
        with queue.transaction(self.db):
            key = str(self.db.total_changes)
            job = queue.enqueue(self.db, key, "customer", "fake", "Sample")
        queue.process_one(self.db, lambda *_: value)
        return job

    def test_invalid_driver_results_require_review(self):
        results = (False, True, {}, [], 0.0, 2.5, -1, "-1", "00", "0.0",
                   "  ", "0", None, b"job", "bad\nID", float("nan"))
        for result in results:
            with self.subTest(result=result):
                job = self.send(result)
                row = queue.get_job(self.db, job)
                self.assertEqual(row["state"], "unknown")
                self.assertIsNone(row["driver_id"])

    def test_valid_identifiers(self):
        for value in (1, "0001", "queue-3", "A:7", "q.17_2"):
            job = self.send(value)
            row = queue.get_job(self.db, job)
            self.assertEqual(row["state"], "submitted")
            self.assertEqual(row["driver_id"], str(value))

    def test_only_boolean_true_confirms_review(self):
        job = self.send(None)
        for value in ("false", "true", 1, 0, object(), [], None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                queue.review_retry(self.db, job, "fake", checked_physical_output=value)
        self.assertEqual(queue.get_job(self.db, job)["state"], "unknown")

    def test_checkout_and_both_slips_rollback_on_commit_failure(self):
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("CREATE TABLE products(id INTEGER PRIMARY KEY)")
        self.db.execute("""CREATE TABLE sales(product INTEGER REFERENCES products(id)
                           DEFERRABLE INITIALLY DEFERRED)""")
        with self.assertRaises(sqlite3.IntegrityError):
            with queue.transaction(self.db):
                self.db.execute("INSERT INTO sales VALUES (404)")
                for kind in ("customer", "preparation"):
                    queue.enqueue(self.db, kind, kind, "fake", "Demo")
        self.assertFalse(self.db.in_transaction)
        for table in ("sales", "print_jobs"):
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0], 0)

    def test_confirmed_on_paper_never_reprints(self):
        job = self.send(None)
        with self.assertRaises(ValueError):
            queue.confirm_printed(self.db, job, checked_physical_output="yes")
        queue.confirm_printed(self.db, job, checked_physical_output=True)
        row = queue.get_job(self.db, job)
        self.assertEqual(row["state"], "confirmed")
        self.assertIsNone(row["driver_id"])
        self.assertEqual(row["attempts"], 1)
        with self.assertRaises(ValueError):
            queue.review_retry(self.db, job, "fake", checked_physical_output=True)
        self.assertIsNone(queue.process_one(self.db, lambda *_: self.fail()))

    def test_never_dispatched_cannot_be_confirmed(self):
        with queue.transaction(self.db):
            job = queue.enqueue(self.db, "no-target", "customer", "", "Demo")
        with self.assertRaises(ValueError):
            queue.confirm_printed(self.db, job, checked_physical_output=True)

    def test_driver_exit_preserves_uncertainty(self):
        with queue.transaction(self.db):
            job = queue.enqueue(self.db, "interrupted", "customer", "fake", "Demo")

        def interrupt(*_):
            self.assertFalse(self.db.in_transaction)
            raise SystemExit()

        with self.assertRaises(SystemExit):
            queue.process_one(self.db, interrupt)
        self.assertEqual(queue.get_job(self.db, job)["state"], "dispatching")
        self.assertEqual(queue.recover_interrupted(self.db), 1)
        self.assertEqual(queue.recover_interrupted(self.db), 0)
        self.assertIsNone(queue.process_one(self.db, lambda *_: "unwanted"))

    def test_adapter_error_does_not_store_receipt_text(self):
        with queue.transaction(self.db):
            job = queue.enqueue(self.db, "throw", "customer", "fake", "Demo")

        def fail(*_):
            raise OSError("private details in driver error")

        queue.process_one(self.db, fail)
        self.assertEqual(queue.get_job(self.db, job)["error"], "OSError")

    def test_review_list_omits_receipt_text(self):
        self.send("accepted")
        failed = self.send(-1)
        with queue.transaction(self.db):
            unconfigured = queue.enqueue(self.db, "empty", "preparation", "", "Demo")
        rows = queue.pending_review(self.db)
        self.assertEqual([row["id"] for row in rows], [failed, unconfigured])
        self.assertTrue(all("payload" not in row for row in rows))
        queue.confirm_printed(self.db, failed, checked_physical_output=True)
        self.assertEqual([r["id"] for r in queue.pending_review(self.db)], [unconfigured])

    def test_upgrade_preserves_existing_queue(self):
        old = queue.connect(":memory:")
        self.addCleanup(old.close)
        old.execute(queue.SCHEMA)
        with queue.transaction(old):
            job = queue.enqueue(old, "prior", "preparation", "fake", "Pre-upgrade")
        queue.initialize(old)
        queue.initialize(old)
        self.assertEqual(queue.get_job(old, job)["payload"], "Pre-upgrade")
        self.assertEqual(queue.process_one(old, lambda *_: 1), job)

    def test_replayed_checkout_cannot_change_destination(self):
        with queue.transaction(self.db):
            job = queue.enqueue(self.db, "same", "customer", "front", "Tea")
            same = queue.enqueue(self.db, "same", "customer", "other", "Tea")
        self.assertEqual(job, same)
        self.assertEqual(queue.get_job(self.db, job)["printer"], "front")

    def test_late_result_does_not_overwrite_new_attempt(self):
        with queue.transaction(self.db):
            job = queue.enqueue(self.db, "late", "customer", "fake", "Demo")

        def stale_driver(*_):
            # Simulate an incorrect concurrent recovery and a newer claim.
            queue.recover_interrupted(self.db)
            queue.review_retry(self.db, job, "fake", checked_physical_output=True)
            self.db.execute("UPDATE print_jobs SET state='dispatching',attempts=2")
            return "old-job"

        with self.assertRaises(RuntimeError):
            queue.process_one(self.db, stale_driver)
        self.assertIsNone(queue.get_job(self.db, job)["driver_id"])
        self.assertEqual(queue.get_job(self.db, job)["attempts"], 2)

    def test_driver_acceptance_then_process_crash(self):
        import pathlib
        import subprocess
        import sys
        import tempfile

        root = pathlib.Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "checkout.sqlite"
            paper = pathlib.Path(folder) / "virtual-paper.txt"
            db = queue.connect(path)
            try:
                queue.initialize(db)
                with queue.transaction(db):
                    job = queue.enqueue(db, "crash", "customer", "fake", "Tea")
            finally:
                db.close()
            child = """
import os, sys, pathlib
import cafe_print_outbox as q
def submit(printer, text, width):
    pathlib.Path(sys.argv[2]).write_text(text, encoding='utf-8')
    os._exit(42)
q.process_one(q.connect(sys.argv[1]), submit)
"""
            run = subprocess.run(
                [sys.executable, "-c", child, str(path), str(paper)], cwd=root, timeout=15
            )
            self.assertEqual(run.returncode, 42)
            db = queue.connect(path)
            try:
                self.assertEqual(queue.recover_interrupted(db), 1)
                self.assertEqual(queue.get_job(db, job)["state"], "unknown")
                self.assertIsNone(queue.process_one(db, lambda *_: "unexpected"))
                self.assertEqual(paper.read_text(encoding="utf-8"), "Tea")
                queue.confirm_printed(db, job, checked_physical_output=True)
                self.assertEqual(queue.pending_review(db), [])
                self.assertIsNone(queue.process_one(db, lambda *_: "unexpected"))
            finally:
                db.close()
