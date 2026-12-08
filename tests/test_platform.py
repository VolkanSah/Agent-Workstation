from __future__ import annotations

import unittest
from unittest.mock import patch

from studio import platform as platform_mod


class PlatformTests(unittest.TestCase):
    def test_snapshot_has_safe_fields(self) -> None:
        snapshot = platform_mod.platform_snapshot()
        for key in (
            "os",
            "python",
            "host_cpus",
            "effective_cpus",
            "hf_space",
            "cgroup_limited",
        ):
            self.assertIn(key, snapshot)
        self.assertIsInstance(snapshot["host_cpus"], int)
        self.assertGreaterEqual(snapshot["effective_cpus"], 1)
        self.assertIsInstance(snapshot["hf_space"], bool)

    def test_cgroup_v2_cpu_quota(self) -> None:
        def fake_read(path: str) -> str | None:
            return {
                "/sys/fs/cgroup/cpu.max": "200000 100000",
                "/sys/fs/cgroup/memory.max": "1073741824",
                "/sys/fs/cgroup/memory.current": "536870912",
            }.get(path)

        with patch.object(platform_mod, "_read", side_effect=fake_read):
            self.assertEqual(platform_mod.cpu_quota(), 2.0)
            limit, used = platform_mod.memory()
            self.assertEqual(limit, 1073741824)
            self.assertEqual(used, 536870912)

    def test_unlimited_cgroup_values_are_ignored(self) -> None:
        def fake_read(path: str) -> str | None:
            return {
                "/sys/fs/cgroup/cpu.max": "max 100000",
                "/sys/fs/cgroup/memory.max": "max",
                "/sys/fs/cgroup/memory.current": "123",
            }.get(path)

        with patch.object(platform_mod, "_read", side_effect=fake_read):
            self.assertIsNone(platform_mod.cpu_quota())
            self.assertEqual(platform_mod._cgroup_v2_memory(), (None, 123))


if __name__ == "__main__":
    unittest.main()
