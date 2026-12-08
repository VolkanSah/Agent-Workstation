from __future__ import annotations

import unittest

from studio.domain import JobSpec, Principal, Role


class DomainTests(unittest.TestCase):
    def test_demo_spec_clamps_values(self) -> None:
        principal = Principal(id="guest:1", role=Role.GUEST)
        spec = JobSpec.demo(999, 999, principal)
        self.assertEqual(spec.params["duration_s"], 300.0)
        self.assertEqual(spec.params["steps"], 100)
        self.assertEqual(spec.actor_id, "guest:1")
        self.assertEqual(spec.tenant_id, "default")

    def test_principal_role_flags(self) -> None:
        owner = Principal(id="o", role=Role.OWNER)
        guest = Principal(id="g", role=Role.GUEST)
        self.assertTrue(owner.is_owner)
        self.assertTrue(owner.can_manage)
        self.assertFalse(guest.can_manage)

    def test_job_spec_is_immutable(self) -> None:
        principal = Principal(id="guest:1", role=Role.GUEST)
        spec = JobSpec.demo(5, 5, principal)
        with self.assertRaises(TypeError):
            spec.params["duration_s"] = 1  # type: ignore[index]


if __name__ == "__main__":
    unittest.main()
