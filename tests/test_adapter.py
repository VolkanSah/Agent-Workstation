from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from studio.adapters.gradio_app import resolve_principal
from studio.domain import Role

from support import make_service


class AdapterPrincipalTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.service = make_service(Path(self._tmp.name))
        self.addCleanup(self.service.close)

    def test_first_login_pins_owner(self) -> None:
        request = SimpleNamespace(session_hash="s1")
        with patch.dict(os.environ, {"SPACE_AUTHOR_NAME": ""}):
            first = resolve_principal(
                self.service,
                {"sub": "abc", "preferred_username": "alice"},
                request,
            )
        self.assertEqual(first.role, Role.OWNER)
        self.assertEqual(self.service.owner_pin(), "abc")
        self.assertEqual(self.service.owner_pin_source(), "tofu")

        with patch.dict(os.environ, {"SPACE_AUTHOR_NAME": ""}):
            second = resolve_principal(
                self.service,
                {"sub": "xyz", "preferred_username": "bob"},
                request,
            )
        self.assertEqual(second.role, Role.GUEST)

    def test_space_author_is_owner_without_tofu(self) -> None:
        request = SimpleNamespace(session_hash="s3")
        with patch.dict(os.environ, {"SPACE_AUTHOR_NAME": "alice"}):
            owner = resolve_principal(
                self.service,
                {"sub": "abc", "preferred_username": "alice"},
                request,
            )
        self.assertEqual(owner.role, Role.OWNER)
        self.assertEqual(self.service.owner_pin(), "abc")
        self.assertEqual(self.service.owner_pin_source(), "space_author")

    def test_space_non_author_is_guest(self) -> None:
        request = SimpleNamespace(session_hash="s4")
        with patch.dict(os.environ, {"SPACE_AUTHOR_NAME": "alice"}):
            guest = resolve_principal(
                self.service,
                {"sub": "xyz", "preferred_username": "bob"},
                request,
            )
        self.assertEqual(guest.role, Role.GUEST)
        self.assertIsNone(self.service.owner_pin())

    def test_space_author_match_is_case_insensitive(self) -> None:
        request = SimpleNamespace(session_hash="s5")
        with patch.dict(os.environ, {"SPACE_AUTHOR_NAME": "Alice"}):
            owner = resolve_principal(
                self.service,
                {"sub": "abc", "preferred_username": "alice"},
                request,
            )
        self.assertEqual(owner.role, Role.OWNER)

    def test_configured_owner_sub_wins(self) -> None:
        service = make_service(Path(self._tmp.name) / "configured", owner_sub="abc")
        self.addCleanup(service.close)
        request = SimpleNamespace(session_hash="s2")
        owner = resolve_principal(service, {"sub": "abc"}, request)
        guest = resolve_principal(service, {"sub": "xyz"}, request)
        self.assertEqual(owner.role, Role.OWNER)
        self.assertEqual(guest.role, Role.GUEST)

    def test_anonymous_guest_uses_session_hash(self) -> None:
        request = SimpleNamespace(session_hash="session-1234567890")
        principal = resolve_principal(self.service, None, request)
        self.assertEqual(principal.role, Role.GUEST)
        self.assertTrue(principal.id.startswith("guest:"))


if __name__ == "__main__":
    unittest.main()
