from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from studio.domain import Principal, Role
from studio.guardian import NotFound

from support import make_service, wait_for


class JobTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.service = make_service(Path(self._tmp.name))
        self.addCleanup(self.service.close)
        self.owner = Principal(id="owner:1", role=Role.OWNER)
        self.guest = Principal(id="guest:1", role=Role.GUEST)

    def test_demo_job_completes_and_logs(self) -> None:
        result = self.service.submit_demo(self.owner, 0.3, 3)
        job_id = result["job"]["job_id"]
        job = wait_for(self.service, self.owner, job_id)
        self.assertEqual(job["status"], "succeeded")
        attached = self.service.attach(self.owner, job_id)
        self.assertIn("[succeeded]", attached["log"])
        events = [e["event"] for e in self.service.audit_tail(self.owner, 20)]
        self.assertIn("job_submitted", events)
        self.assertIn("job_finished", events)

    def test_stop_marks_job_stopped(self) -> None:
        result = self.service.submit_demo(self.owner, 5.0, 10)
        job_id = result["job"]["job_id"]
        stop = self.service.stop(self.owner, job_id)
        self.assertTrue(stop["ok"])
        job = wait_for(self.service, self.owner, job_id)
        self.assertEqual(job["status"], "stopped")

    def test_guest_isolation(self) -> None:
        other = Principal(id="guest:2", role=Role.GUEST)
        result = self.service.submit_demo(self.guest, 0.2, 2)
        job_id = result["job"]["job_id"]
        wait_for(self.service, self.guest, job_id)

        self.assertTrue(
            any(j["job_id"] == job_id for j in self.service.list_jobs(self.guest))
        )
        self.assertFalse(
            any(j["job_id"] == job_id for j in self.service.list_jobs(other))
        )
        self.assertTrue(
            any(j["job_id"] == job_id for j in self.service.list_jobs(self.owner))
        )
        with self.assertRaises(NotFound):
            self.service.attach(other, job_id)

    def test_jobs_survive_restart(self) -> None:
        result = self.service.submit_demo(self.owner, 0.2, 2)
        job_id = result["job"]["job_id"]
        wait_for(self.service, self.owner, job_id)
        self.service.close()

        reopened = make_service(Path(self._tmp.name))
        self.addCleanup(reopened.close)
        jobs = reopened.list_jobs(self.owner)
        self.assertTrue(any(j["job_id"] == job_id for j in jobs))


if __name__ == "__main__":
    unittest.main()
