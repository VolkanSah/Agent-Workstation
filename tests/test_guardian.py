from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from studio.domain import JobRecord, JobSpec, Principal, Role
from studio.guardian import AuditLog, Forbidden, Guardian, Limits


class GuardianTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.audit = AuditLog(Path(self._tmp.name) / "audit.jsonl")
        self.guardian = Guardian(self.audit, Limits())
        self.owner = Principal(id="owner:1", role=Role.OWNER)
        self.guest = Principal(id="guest:1", role=Role.GUEST)

    def test_guest_duration_limit_is_audited(self) -> None:
        spec = JobSpec.demo(20, 5, self.guest)
        with self.assertRaises(Forbidden):
            self.guardian.check_submit(self.guest, spec, 0, 0)
        tail = self.audit.tail(5)
        self.assertEqual(tail[-1]["event"], "access_denied")
        self.assertEqual(tail[-1]["details"]["reason"], "guest_duration")

    def test_guest_concurrency_limit(self) -> None:
        spec = JobSpec.demo(5, 5, self.guest)
        with self.assertRaises(Forbidden):
            self.guardian.check_submit(self.guest, spec, 2, 2)

    def test_owner_can_submit(self) -> None:
        spec = JobSpec.demo(30, 10, self.owner)
        self.guardian.check_submit(self.owner, spec, 0, 0)

    def test_view_filtering(self) -> None:
        spec = JobSpec.demo(5, 2, self.guest)
        record = JobRecord(job_id="j1", spec=spec)
        other = Principal(id="guest:2", role=Role.GUEST)
        self.assertTrue(self.guardian.can_view(self.guest, record))
        self.assertFalse(self.guardian.can_view(other, record))
        self.assertTrue(self.guardian.can_view(self.owner, record))

    def test_audit_chain_links_entries(self) -> None:
        self.audit.record("one", self.owner, a=1)
        self.audit.record("two", self.guest, b="x")
        self.audit.record("three", self.owner, c=True)
        entries = self.audit.tail(10)
        self.assertEqual(len(entries), 3)
        previous = ""
        for entry in entries:
            self.assertEqual(entry["prev"], previous)
            body = dict(entry)
            claimed = body.pop("hash")
            payload = json.dumps(
                body, sort_keys=True, separators=(",", ":"), ensure_ascii=True
            )
            self.assertEqual(
                claimed, hashlib.sha256(payload.encode("utf-8")).hexdigest()
            )
            previous = claimed

    def test_verify_accepts_intact_chain(self) -> None:
        self.audit.record("one", self.owner, a=1)
        self.audit.record("two", self.guest, b="x")
        result = self.audit.verify()
        self.assertTrue(result["ok"])
        self.assertEqual(result["entries"], 2)
        self.assertIsNone(result["broken_at"])

    def test_verify_detects_tampering(self) -> None:
        self.audit.record("one", self.owner, a=1)
        self.audit.record("two", self.guest, b="x")
        lines = self.audit.path.read_text(encoding="utf-8").splitlines()
        first = json.loads(lines[0])
        first["details"]["a"] = 999
        lines[0] = json.dumps(first, sort_keys=True, ensure_ascii=True)
        self.audit.path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        result = self.audit.verify()
        self.assertFalse(result["ok"])
        self.assertEqual(result["broken_at"], 1)
        self.assertEqual(result["reason"], "hash_mismatch")


if __name__ == "__main__":
    unittest.main()
