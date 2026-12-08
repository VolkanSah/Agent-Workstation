from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from studio.domain import Principal, Role
from studio.guardian import Forbidden

from support import make_service, wait_for


class ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.service = make_service(Path(self._tmp.name))
        self.addCleanup(self.service.close)
        self.owner = Principal(id="owner:1", role=Role.OWNER)
        self.guest = Principal(id="guest:1", role=Role.GUEST)

    def test_health_reports_role_and_limits(self) -> None:
        info = self.service.health(self.guest)
        self.assertEqual(info["role"], "guest")
        self.assertIn("guest_max_duration_s", info["limits"])

    def test_audit_is_owner_only(self) -> None:
        with self.assertRaises(Forbidden):
            self.service.audit_tail(self.guest)
        entries = self.service.audit_tail(self.owner, 10)
        self.assertTrue(entries)
        self.assertEqual(entries[-1]["event"], "access_denied")

    def test_verify_audit_is_owner_only(self) -> None:
        with self.assertRaises(Forbidden):
            self.service.verify_audit(self.guest)
        result = self.service.verify_audit(self.owner)
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(result["entries"], 1)

    def test_owner_pin_roundtrip(self) -> None:
        self.assertIsNone(self.service.owner_pin())
        self.service.pin_owner("abc123")
        self.assertEqual(self.service.owner_pin(), "abc123")

    def test_submit_and_snapshot(self) -> None:
        result = self.service.submit_demo(self.owner, 0.2, 2)
        job_id = result["job"]["job_id"]
        wait_for(self.service, self.owner, job_id)
        jobs = self.service.list_jobs(self.owner)
        self.assertTrue(any(j["job_id"] == job_id for j in jobs))


if __name__ == "__main__":
    unittest.main()
