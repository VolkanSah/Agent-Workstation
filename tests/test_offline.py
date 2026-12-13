"""Offline-/CPU-Testsuite (0 GPU) – ausführbar lokal ODER isoliert im Space-Container via /run_cpu.

Start:
  python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import base64
import hashlib
import inspect
import json
import os
import stat
import sys
import tempfile
import time
import types
import unittest
import warnings
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

warnings.filterwarnings("ignore", category=ResourceWarning)

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runtime_config as rc  # noqa: E402


class _FakeRequest:
    def __init__(self, headers: dict[str, str] | None = None, session_hash: str = "sess-abc") -> None:
        self.headers = headers or {}
        self.cookies = {}
        self.session_hash = session_hash


def _profile(sub: str, username: str) -> dict[str, str]:
    return {"sub": sub, "preferred_username": username, "name": username, "profile": f"https://huggingface.co/{username}"}


class BaseSandboxCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_obj = tempfile.TemporaryDirectory(prefix="aw_test_")
        self.tmp = Path(self.tmp_obj.name)
        import jobregistry
        import mailbox
        import storage

        storage._STORE_SINGLETON = None
        jobregistry._JOBS.clear()
        mailbox._ITEMS.clear()
        rc._NONCE_CACHE.clear()
        rc._AUDIT_BUFFER.clear()
        self.env = {
            "SPACE_DEBUG_MODE": "dev",
            "SHOW_USER_INSTANCE_IN_UI": "true",
            "SHOWCASE_MODE": "true",
            "AGENT_ALLOW_GPU": "0",
            "AGENT_HF_TOKEN": "hf_TESTSECRETDONOTLEAK1234567890ABCDEFG",
            "AGENT_OWNER_KEY": "owner-test-key-§123!",
            "AGENT_WORKER_TOKEN": "worker-secret-token-987654",
            "SPACE_SIGNING_SECRET": "hf-signing-secret-should-stay-for-gradio",
            "SPACE_AUTHOR_NAME": "example_author",
            "SPACE_REPO_NAME": "workstation",
            "HF_SPACE_ID": "example_author/workstation",
            "AGENT_MOUNT_PATH": str(self.tmp / "data"),
            "AGENT_PUBLIC_MOUNT_PATH": str(self.tmp / "public_files"),
            "AGENT_WORK_DIR": str(self.tmp / "work"),
            "AGENT_LOCAL_DIR": str(self.tmp / "local"),
        }
        (self.tmp / "data").mkdir(parents=True, exist_ok=True)
        (self.tmp / "public_files").mkdir(parents=True, exist_ok=True)
        rc.bootstrap_from_env(self.env)
        storage.get_store()  # registriert Identity-Pinner

    def tearDown(self) -> None:
        import storage

        storage._STORE_SINGLETON = None
        rc.register_identity_pinner(None)
        rc.bootstrap_from_env({"AGENT_MOUNT_PATH": "/tmp/nonexistent_aw_teardown"})
        self.tmp_obj.cleanup()


class TestRuntimeConfigRolesAndEd25519(BaseSandboxCase):
    def test_fail_closed_debug_and_showcase_modes(self) -> None:
        for bad in ("", "banana", "TRUEE"):
            cfg = rc.bootstrap_from_env({**self.env, "SPACE_DEBUG_MODE": bad, "SHOWCASE_MODE": "auto", "SHOW_USER_INSTANCE_IN_UI": ""})
            self.assertEqual(cfg.debug_mode, "false")
            self.assertTrue(cfg.showcase_active)
            self.assertFalse(cfg.show_user_instances)
        cfg = rc.bootstrap_from_env({**self.env, "SPACE_DEBUG_MODE": "true", "SHOWCASE_MODE": "auto"})
        self.assertFalse(cfg.showcase_active)
        # WICHTIG: Auch ohne Showcase bekommen Gäste KEINE Shell-Rechte!
        vis = rc.resolve_actor(request=_FakeRequest(), profile=None)
        self.assertFalse(vis.can_execute)
        self.assertFalse(vis.can_demo_blender)

    def test_secretbox_scrub_and_repr(self) -> None:
        box = rc.get_secrets()
        self.assertTrue(box.verify_owner_key("owner-test-key-§123!"))
        self.assertTrue(box.verify_worker_token("worker-secret-token-987654"))
        self.assertFalse(box.verify_worker_token("wrong"))
        leaked = "tok=hf_TESTSECRETDONOTLEAK1234567890ABCDEFG key=owner-test-key-§123! Bearer abcdef123456789 sign=hf-signing-secret-should-stay-for-gradio w=worker-secret-token-987654"
        cleaned = box.scrub(leaked)
        for secret in ("hf_TESTSECRET", "owner-test-key", "abcdef123456789", "hf-signing-secret", "worker-secret-token"):
            self.assertNotIn(secret, cleaned)
        self.assertNotIn("worker-secret", repr(box))

    def test_purge_preserves_gradio_runtime_only(self) -> None:
        saved = dict(os.environ)
        try:
            os.environ.update(self.env)
            os.environ["AWS_SECRET_ACCESS_KEY"] = "aws-fake-secret-value-123"
            rc.bootstrap_from_env()
            for gone in ("AGENT_HF_TOKEN", "AGENT_OWNER_KEY", "AGENT_WORKER_TOKEN", "AWS_SECRET_ACCESS_KEY"):
                self.assertNotIn(gone, os.environ)
            self.assertEqual(os.environ.get("SPACE_SIGNING_SECRET"), "hf-signing-secret-should-stay-for-gradio")
            self.assertEqual(rc.get_secrets().hf_token, self.env["AGENT_HF_TOKEN"])
        finally:
            os.environ.clear()
            os.environ.update(saved)
            rc.bootstrap_from_env(self.env)

    def test_request_username_is_ignored_oauth_sub_pinned(self) -> None:
        # 1) Altes request.username-Feld ohne OAuthProfile darf KEIN Owner sein!
        fake_basic = _FakeRequest()
        fake_basic.username = "example_author"  # type: ignore[attr-defined]
        self.assertFalse(rc.resolve_actor(request=fake_basic, profile=None).is_owner)

        # 2) Erster echter OAuth-Login des SPACE_AUTHOR_NAME pinnt sub="1001"
        owner_first = rc.resolve_actor(profile=_profile("1001", "example_author"))
        self.assertTrue(owner_first.is_owner)
        self.assertEqual(owner_first.auth_via, "oauth-sub")
        pin_file = self.tmp / "data" / "bucket_rules" / "owner_identity.json"
        self.assertTrue(pin_file.is_file())
        self.assertEqual(json.loads(pin_file.read_text())["sub"], "1001")

        # 3) Username-Recycling-Angriff: gleicher Username, ANDERE sub -> KEIN Owner!
        attacker = rc.resolve_actor(profile=_profile("9999", "example_author"))
        self.assertFalse(attacker.is_owner)
        self.assertEqual(attacker.role, "guest")
        self.assertTrue(attacker.is_hf_logged_in)

        # 4) Echter Owner benennt sich um (gleiche sub="1001") -> bleibt Owner!
        renamed = rc.resolve_actor(profile=_profile("1001", "renamed_author"))
        self.assertTrue(renamed.is_owner)

        # 5) Fremde Gäste bekommen gehashte actor_id (kein roher Username im actor_id!)
        self.assertNotIn("example_author", attacker.actor_id)
        self.assertTrue(attacker.actor_id.startswith("hf:"))

    def test_owner_sub_env_override_blocks_tofu(self) -> None:
        rc.bootstrap_from_env({**self.env, "AGENT_OWNER_SUB": "424242"})
        impostor = rc.resolve_actor(profile=_profile("1001", "example_author"))
        self.assertFalse(impostor.is_owner)
        real = rc.resolve_actor(profile=_profile("424242", "whatever_name"))
        self.assertTrue(real.is_owner)

    def test_ed25519_local_signature_tamper_replay_expiry(self) -> None:
        import agent_client as ac
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        priv = Ed25519PrivateKey.generate()
        pub_b64 = base64.b64encode(priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
        rc.bootstrap_from_env({**self.env, "AGENT_APPROVER_PUBKEY": pub_b64})

        ts = int(time.time())
        nonce = "nonce-abcdefghijklmno-123456"
        body_sha = hashlib.sha256(b"{}").hexdigest()
        sig = base64.b64encode(priv.sign(ac.agent_signing_payload("health", ts, nonce, body_sha))).decode()
        hdrs = {
            "X-Agent-Timestamp": str(ts),
            "X-Agent-Nonce": nonce,
            "X-Agent-Body-Sha256": body_sha,
            "X-Agent-Signature": sig,
        }
        act = rc.resolve_actor(request=_FakeRequest(headers=hdrs), api_name="health")
        self.assertTrue(act.is_owner)
        self.assertEqual(act.auth_via, "ed25519")

        # Replay mit exakt derselben Nonce -> abgelehnt!
        replay = rc.resolve_actor(request=_FakeRequest(headers=hdrs), api_name="health")
        self.assertFalse(replay.is_owner)

        # Signatur für health gilt NICHT für run_cpu!
        nonce2 = "nonce-abcdefghijklmno-222222"
        sig2 = base64.b64encode(priv.sign(ac.agent_signing_payload("health", ts, nonce2, body_sha))).decode()
        wrong_api = rc.resolve_actor(request=_FakeRequest(headers={**hdrs, "X-Agent-Nonce": nonce2, "X-Agent-Signature": sig2}), api_name="run_cpu")
        self.assertFalse(wrong_api.is_owner)

        # Abgelaufener Timestamp (> 120 s) -> abgelehnt!
        old_ts = ts - 300
        sig_old = base64.b64encode(priv.sign(ac.agent_signing_payload("health", old_ts, "nonce-old-123456789012", body_sha))).decode()
        expired = rc.resolve_actor(request=_FakeRequest(headers={**hdrs, "X-Agent-Timestamp": str(old_ts), "X-Agent-Nonce": "nonce-old-123456789012", "X-Agent-Signature": sig_old}), api_name="health")
        self.assertFalse(expired.is_owner)

        # StudioClient lädt lokalen Privkey & gibt ihn nie in repr aus
        key_file = self.tmp / "local_priv.bin"
        from cryptography.hazmat.primitives.serialization import PrivateFormat, NoEncryption

        key_file.write_bytes(priv.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption()))
        os.environ["AGENT_APPROVER_PRIVKEY_PATH"] = str(key_file)
        try:
            sc = ac.StudioClient(space_id="foo/bar")
            self.assertIsNotNone(sc._ed_key)
            self.assertNotIn("local_priv", repr(sc))
        finally:
            os.environ.pop("AGENT_APPROVER_PRIVKEY_PATH", None)

    def test_exception_in_profile_fails_closed(self) -> None:
        class _BadProfile(dict):
            def get(self, *a, **k):
                raise RuntimeError("boom")

        act = rc.resolve_actor(profile=_BadProfile())
        self.assertEqual(act.role, "visitor")
        self.assertFalse(act.can_execute)


class TestPathsStorageAndZip(BaseSandboxCase):
    def test_safe_relpath_and_public_alias(self) -> None:
        from storage import PUBLIC_ROOT, UnsafePathError, route_write_path, safe_relpath

        for bad in ("../etc/passwd", "a/../../b", "..", "/proc/self/environ", "C:\\Windows\\win.ini", "a\x00b"):
            with self.assertRaises(UnsafePathError, msg=bad):
                safe_relpath(bad)
        self.assertEqual(safe_relpath("public/x.png"), f"{PUBLIC_ROOT}/x.png")
        self.assertEqual(safe_relpath(f"hf://buckets/me/bkt/{PUBLIC_ROOT}/x.png"), f"{PUBLIC_ROOT}/x.png")
        # Dedizierter Public-Bucket trägt Keys OHNE führendes public_showcase_files/; Mount-Pfad ebenfalls mappen:
        self.assertEqual(safe_relpath(f"hf://buckets/me/{PUBLIC_ROOT}/gallery/x.png"), f"{PUBLIC_ROOT}/gallery/x.png")
        self.assertEqual(safe_relpath("/public_files/gallery/x.png"), f"{PUBLIC_ROOT}/gallery/x.png")
        with self.assertRaises(UnsafePathError):
            safe_relpath(f"hf://buckets/me/{PUBLIC_ROOT}/../secret")
        self.assertEqual(route_write_path("random_dir/file.txt"), "misc/random_dir/file.txt")

    def test_guest_allowlist_and_showcase_seed(self) -> None:
        from storage import PUBLIC_ROOT, AccessDeniedError, check_actor_path, get_store

        guest = rc.resolve_actor(profile=_profile("555", "visitor1"))
        with self.assertRaises(AccessDeniedError):
            check_actor_path(guest, "home/owner/config.json", write=False)
        self.assertEqual(check_actor_path(guest, f"{PUBLIC_ROOT}/manifest.json"), f"{PUBLIC_ROOT}/manifest.json")
        st = get_store()
        sc = st.showcase_content()
        self.assertGreaterEqual(len(sc["steps"]), 3)
        self.assertTrue(sc["steps"][1]["has_scene"])
        # Owner-Home ist für Gast weder im Tree noch in Outputs sichtbar
        tree_txt = json.dumps(st.list_tree(actor=guest))
        self.assertNotIn("home/owner", tree_txt)
        # Sobald der Gast eigene Demo-Outputs hat, erscheint sein gekapseltes `my_home` im Baum
        (self.tmp / "data" / guest.home_prefix).mkdir(parents=True, exist_ok=True)
        (self.tmp / "data" / guest.home_prefix / "demo.txt").write_text("mine", "utf-8")
        self.assertIn("my_home", json.dumps(st.list_tree(actor=guest)))

    def test_delta_sync_and_publish(self) -> None:
        from storage import PUBLIC_ROOT, get_store

        st = get_store()
        ws = self.tmp / "ws"
        (ws / "outputs").mkdir(parents=True)
        (ws / "outputs" / "pic.png").write_bytes(b"fakepng")
        after = st.snapshot_manifest(ws)
        uri, nb = st.sync_files(ws, ["outputs/pic.png"], "home/owner/workspaces/demo")
        self.assertEqual(nb, 7)
        pub_uri = st.set_public("home/owner/workspaces/demo/outputs/pic.png", True)
        self.assertIn(f"{PUBLIC_ROOT}/gallery/", pub_uri)
        self.assertNotIn("home/owner", pub_uri)
        guest_rows = st.list_outputs(f"{PUBLIC_ROOT}/", actor=rc.resolve_actor())
        self.assertTrue(any("pic.png" in r[0] for r in guest_rows))
        st.set_public("home/owner/workspaces/demo/outputs/pic.png", False)
        self.assertFalse(any("pic.png" in r[0] for r in st.list_outputs(f"{PUBLIC_ROOT}/", actor=rc.resolve_actor())))

    def test_zip_slip_and_symlink_rejected(self) -> None:
        from workers import _safe_extract_zip

        for name in ("../evil.txt", "/abs.txt", "..\\evil.txt"):
            zp = self.tmp / "bad.zip"
            with zipfile.ZipFile(zp, "w") as zf:
                zf.writestr(name, "boom")
            with self.assertRaises(ValueError):
                _safe_extract_zip(str(zp), self.tmp / "unz")
        zp = self.tmp / "link.zip"
        with zipfile.ZipFile(zp, "w") as zf:
            zi = zipfile.ZipInfo("assets/link")
            zi.create_system = 3
            zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(zi, "/etc/passwd")
        with self.assertRaises(ValueError):
            _safe_extract_zip(str(zp), self.tmp / "unz")


class TestDualBucketPublicSecurity(BaseSandboxCase):
    def test_scoped_public_bucket_never_becomes_private_bucket(self) -> None:
        import storage

        fake_who = {
            "name": "example_author",
            "auth": {
                "accessToken": {
                    "fineGrained": {
                        "scoped": [
                            # Absichtlich Public ZUERST (alphabetisch wie im echten HF whoami!)
                            {"entity": {"type": "bucket", "name": "example_author/public_showcase_files"}},
                            {"entity": {"type": "space", "name": "example_author/workstation"}},
                            {"entity": {"type": "bucket", "name": "example_author/workstation"}},
                            {"entity": {"type": "dataset", "name": "example_author/agent-state"}},
                        ]
                    }
                }
            },
        }
        env = {
            **self.env,
            "AGENT_HF_TOKEN": "hf_MOCKEDSCOPES1234567890ABCDEFGHIJ",
        }
        env.pop("AGENT_PUBLIC_MOUNT_PATH", None)
        rc.bootstrap_from_env(env)
        storage._STORE_SINGLETON = None
        with mock.patch("huggingface_hub.HfApi.whoami", return_value=fake_who), mock.patch(
            "huggingface_hub.HfApi.bucket_info", return_value=types.SimpleNamespace(id="example_author/public_showcase_files")
        ), mock.patch("huggingface_hub.HfApi.repo_exists", return_value=True), mock.patch(
            "huggingface_hub.HfApi.batch_bucket_files", return_value=None
        ), mock.patch("huggingface_hub.HfApi.download_bucket_files", return_value=None):
            st = storage.get_store()
            self.assertEqual(st.bucket_id, "example_author/workstation")
            self.assertEqual(st.public_bucket_id, "example_author/public_showcase_files")
            self.assertEqual(st.dataset_repo, "example_author/agent-state")

    def test_dedicated_public_mount_vs_private_fallback(self) -> None:
        import storage

        st = storage.get_store()
        pub = self.tmp / "public_files"
        self.assertTrue(st.has_dedicated_public())
        self.assertTrue((pub / "manifest.json").is_file())
        self.assertTrue((pub / "index.html").is_file())
        self.assertFalse((self.tmp / "data" / storage.PUBLIC_ROOT).exists())
        self.assertIn(storage.PUBLIC_ROOT, json.dumps(st.list_tree(actor=rc.resolve_actor())))

        # Ohne zweiten Mount (z. B. einfacher Fork): sauberer Fallback nach /data/public_showcase_files/
        # Auf dem echten Space existiert /public_files wirklich -> nicht existierenden Pfad setzen, um Fork zu simulieren.
        env2 = dict(self.env)
        env2["AGENT_PUBLIC_MOUNT_PATH"] = str(self.tmp / "no_public_mount")
        env2["AGENT_LOCAL_DIR"] = str(self.tmp / "local_fb")
        rc.bootstrap_from_env(env2)
        storage._STORE_SINGLETON = None
        st2 = storage.get_store()
        self.assertFalse(st2.has_dedicated_public())
        fb = self.tmp / "data" / storage.PUBLIC_ROOT
        self.assertTrue((fb / "manifest.json").is_file())
        f = self.tmp / "fb.txt"
        f.write_text("hello", "utf-8")
        st2.upload_file(f, "home/owner/fb.txt")
        st2.set_public("home/owner/fb.txt", True)
        self.assertEqual(len(list((fb / "gallery").glob("*_fb.txt"))), 1)
        rep = st2.cleanup_public("gallery/", confirm=True)
        self.assertEqual(rep["removed"], 1, rep)
        self.assertTrue((fb / "manifest.json").is_file())

    def test_publish_guards_deterministic_target_and_role(self) -> None:
        import storage

        st = storage.get_store()
        guest = rc.resolve_actor(profile=_profile("999", "mallory"))
        with self.assertRaises(storage.AccessDeniedError):
            st.set_public("home/owner/x.png", True, actor=guest)
        with self.assertRaises(storage.AccessDeniedError):
            st.cleanup_public("gallery/", confirm=False, actor=guest)

        benign = self.tmp / "public_files" / "manifest.json"
        for secret_name in (".env", "id_ed25519", "server.pem", "owner_identity.json", "credentials.json"):
            with self.assertRaises(storage.UnsafePathError, msg=f"upload {secret_name}"):
                st.upload_file(benign, f"{storage.PUBLIC_ROOT}/uploads/{secret_name}")
            with self.assertRaises(storage.UnsafePathError, msg=f"target {secret_name}"):
                st.public_target_for(f"home/owner/{secret_name}")

        a = st.public_target_for("home/owner/private_client/job_a/frame_0001.png")
        b = st.public_target_for("home/owner/private_client/job_b/frame_0001.png")
        self.assertNotEqual(a, b)
        self.assertEqual(a, st.public_target_for("home/owner/private_client/job_a/frame_0001.png"))
        self.assertNotIn("private_client", a)

        # Größenlimit im Public-Bucket (Schutz vor versehentlichen Multi-GB-Uploads)
        big = self.tmp / "big.bin"
        big.write_bytes(b"x" * 1_100_000)
        st.upload_file(big, "home/owner/big.bin")
        rc.bootstrap_from_env({**self.env, "AGENT_PUBLIC_MAX_FILE_MB": "1"})
        try:
            with self.assertRaises(ValueError):
                st.set_public("home/owner/big.bin", True)
        finally:
            rc.bootstrap_from_env(self.env)

    def test_agent_with_owner_key_can_cleanup_public_dry_run_first(self) -> None:
        import storage

        st = storage.get_store()
        agent = rc.resolve_actor(request=_FakeRequest(headers={"X-Agent-Owner-Key": "owner-test-key-§123!"}))
        self.assertTrue(agent.is_owner)
        self.assertTrue(agent.can_admin)
        for name in ("one.txt", "two.txt"):
            p = self.tmp / name
            p.write_text("demo-" + name, "utf-8")
            st.upload_file(p, f"home/owner/work/{name}")
            st.set_public(f"home/owner/work/{name}", True, actor=agent)

        dry = st.cleanup_public("gallery/", confirm=False, actor=agent)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["matched"], 2)
        self.assertEqual(dry["removed"], 0)
        self.assertEqual(len(list((self.tmp / "public_files" / "gallery").glob("*.txt"))), 2)

        done = st.cleanup_public("public_showcase_files/gallery/", confirm=True, actor=agent)
        self.assertFalse(done["dry_run"])
        self.assertEqual(done["removed"], 2)
        self.assertEqual(done["errors"], [])
        self.assertEqual(list((self.tmp / "public_files" / "gallery").glob("*.txt")), [])
        # Kern-Tutorial & Demo-Seite unversehrt:
        for keep in ("manifest.json", "index.html", "steps/01_welcome.md", "steps/02_first_render.py"):
            self.assertTrue((self.tmp / "public_files" / keep).is_file(), keep)
        for bad in ("", "public_showcase_files/", "steps/", "manifest.json", "index.html", "../home/", "home/owner/"):
            with self.assertRaises(storage.UnsafePathError, msg=bad):
                st.cleanup_public(bad, confirm=True, actor=agent)

    def test_api_fallback_routes_private_and_public_buckets_separately(self) -> None:
        import storage

        calls: list[tuple[str, str, Any]] = []

        def _fake_batch(bucket_id: str, *, add=None, copy=None, delete=None, token=None):
            if add:
                calls.append((bucket_id, "add", [(type(s).__name__, d) for s, d in add]))
            if delete:
                calls.append((bucket_id, "delete", list(delete)))

        def _fake_tree(bucket_id: str, prefix: str | None = None, *, recursive: bool | None = None, token=None):
            if bucket_id == "example_author/public_showcase_files":
                pref = prefix or ""
                items = [("gallery/a.txt", 4), ("gallery/b.txt", 6), ("manifest.json", 50)]
                return [
                    types.SimpleNamespace(type="file", path=p, size=sz, mtime=None, uploaded_at=None)
                    for p, sz in items
                    if not pref or p.startswith(pref)
                ]
            return []

        # Beide Mount-Pfade auf nicht existierende Pfade zeigen lassen: Auf dem echten Space wären sonst
        # /data und /public_files echte FUSE-Mounts und der Test würde nicht den API-Fallback ausüben!
        env = dict(self.env)
        env.update(
            {
                "AGENT_HF_TOKEN": "hf_MOCKEDAPIFALLBACK1234567890ABCDE",
                "HF_BUCKET_ID": "example_author/private_bkt",
                "AGENT_PUBLIC_BUCKET_ID": "example_author/public_showcase_files",
                "AGENT_MOUNT_PATH": str(self.tmp / "no_private_mount"),
                "AGENT_PUBLIC_MOUNT_PATH": str(self.tmp / "no_public_mount"),
            }
        )
        rc.bootstrap_from_env(env)
        storage._STORE_SINGLETON = None
        src = self.tmp / "priv.txt"
        src.write_text("private", "utf-8")
        with mock.patch("huggingface_hub.HfApi.whoami", return_value={"name": "example_author"}), mock.patch(
            "huggingface_hub.HfApi.bucket_info", return_value=types.SimpleNamespace(id="example_author/public_showcase_files")
        ), mock.patch("huggingface_hub.HfApi.create_bucket", return_value=None), mock.patch(
            "huggingface_hub.HfApi.batch_bucket_files", side_effect=_fake_batch
        ), mock.patch("huggingface_hub.HfApi.download_bucket_files", return_value=None), mock.patch(
            "huggingface_hub.HfApi.list_bucket_tree", side_effect=_fake_tree
        ):
            st = storage.get_store()
            self.assertTrue(st.public_api_ready)
            st.upload_file(src, "home/owner/priv.txt")
            rep = st.cleanup_public("gallery/", confirm=True)
            self.assertEqual(rep["removed"], 2, rep)
            seed_buckets = {b for b, op, payload in calls if op == "add" and any(d == "manifest.json" for _, d in payload)}
            self.assertEqual(seed_buckets, {"example_author/public_showcase_files"})
            self.assertIn(("example_author/private_bkt", "add", [("str", "home/owner/priv.txt")]), calls)
            self.assertIn(("example_author/public_showcase_files", "delete", ["gallery/a.txt"]), calls)
            self.assertNotIn(("example_author/private_bkt", "delete", ["gallery/a.txt"]), calls)


class TestGuestSandboxAndJobRegistry(BaseSandboxCase):
    def test_guest_ast_allowlist_blocks_dangerous_code(self) -> None:
        from workers import validate_guest_blender_script

        validate_guest_blender_script("import bpy, math\nbpy.ops.mesh.primitive_cube_add(size=2)\n")
        bad_snippets = [
            "import os\nos.system('id')",
            "from pathlib import Path",
            "open('/etc/passwd')",
            "__import__('os')",
            "eval('1+1')",
            "bpy.ops.render.render(write_still=True)",
            "bpy.ops.wm.open_mainfile(filepath='/data/x.blend')",
            "obj = bpy.context.scene.__class__",
            "getattr(bpy, 'app')",
            "x = (lambda: 1)()",
            # Alias- & IO-Umgehungen: Public-Bucket darf nur unsere App schreiben, /data privat bleiben
            "from bpy import ops\nops.render.render(write_still=True)",
            "import bpy as b\no = b.ops\nr = o.render\nr.render(write_still=True)",
            "from bpy.ops.render import render\nrender(write_still=True)",
            "import bpy\nw = bpy.ops.wm\nw.save_as_mainfile(filepath='/public_files/x.blend')",
            "import bpy\nbpy.ops.wm.obj_export(filepath='/public_files/evil.obj')",
            "import bpy\nbpy.data.images.load('/data/home/owner/private.png')",
            "import bpy\nim = bpy.data.images.new('x', 4, 4)\nim.save_render('/public_files/evil.png')",
            "import bpy\nbpy.data.libraries.write('/public_files/x.blend', set())",
            "import bpy\nbpy.data.texts.load('/data/home/owner/config.json')",
            "import bpy\nbpy.app.timers.register(lambda: None)",
            "import bpy\nbpy.utils.execfile('/tmp/x')",
            "import bpy\nwith open('/public_files/x', 'w') as f:\n    pass",
            "import bpy\nprint(type(()).mro())",
            "from math import *\nprint(1)",
            "import bpy\nbpy.ops.preferences.addon_install(filepath='/tmp/a.zip')",
        ]
        for snippet in bad_snippets:
            with self.assertRaises(PermissionError, msg=snippet):
                validate_guest_blender_script(snippet)
        with self.assertRaises(PermissionError):
            validate_guest_blender_script("import bpy\n#" + "a" * 9000)
        # Erlaubter Szenebau (inkl. Seed-Demo & harmloser Alias) bleibt möglich:
        from storage import get_store

        validate_guest_blender_script("from bpy import ops\nops.mesh.primitive_cube_add(size=1)\n")
        sc = get_store().showcase_content()
        demo_code = next(s["scene_code"] for s in sc["steps"] if s.get("has_scene"))
        validate_guest_blender_script(demo_code)

    def test_showcase_guest_demo_never_persists_to_buckets(self) -> None:
        import storage

        anon = rc.resolve_actor()
        self.assertFalse(anon.is_owner)
        self.assertFalse(storage.can_persist_private(anon))
        self.assertTrue(storage.can_persist_private(storage.OWNER_ACTOR))
        st = storage.get_store()
        with mock.patch.object(st, "_write_state_json", wraps=st._write_state_json) as w_state:
            for i in range(25):
                st.log_job("blender_render", "error", {"job_id": f"j{i}", "error": "/secret/host/path"}, actor=anon)
            self.assertEqual(w_state.call_count, 0, "Flüchtige Gast-Jobs dürfen nie in den privaten Bucket!")
            kept = st.load_jobs(anon)
            self.assertLessEqual(len(kept), 20)
            self.assertNotIn("error", kept[0]["details"])
            self.assertFalse((Path(st.mount_path) / st._jobs_bucket_rel(anon)).exists())

    def test_guest_restricted_builtins_runtime(self) -> None:
        import re
        from workers import BLENDER_ENTRY

        m = re.search(r"def make_guest_builtins\(\):[\s\S]*?\n    return safe\n", BLENDER_ENTRY)
        self.assertIsNotNone(m)
        ns: dict[str, Any] = {}
        exec(m.group(0), ns)  # nur die isolierte Factory-Funktion testen
        sb = ns["make_guest_builtins"]()
        for missing in ("open", "eval", "exec", "compile", "getattr", "setattr", "globals", "locals", "vars", "type"):
            self.assertNotIn(missing, sb)
        self.assertEqual(sb["__import__"]("math").sqrt(9), 3.0)
        with self.assertRaises(ImportError):
            sb["__import__"]("os")
        with self.assertRaises(ImportError):
            sb["__import__"]("pathlib")

    def test_guest_caps_and_anon_gpu_blocked(self) -> None:
        from workers import apply_guest_blender_caps, release_anon_slot

        anon = rc.resolve_actor(request=_FakeRequest(session_hash="anon1"))
        with self.assertRaises(PermissionError):
            apply_guest_blender_caps(
                anon, samples=64, device="OPTIX", resolution_pct=200, frame_start=1, frame_end=10,
                timeout=600, script_code="import bpy", assets_zip=None, trace=[],
            )
        try:
            capped = apply_guest_blender_caps(
                anon, samples=64, device="CPU", resolution_pct=200, frame_start=1, frame_end=10,
                timeout=600, script_code="import bpy", assets_zip=None, trace=[],
            )
            self.assertEqual(capped["samples"], 8)
            self.assertEqual(capped["max_pixels"], 256)
            self.assertEqual(capped["frame_end"], 1)
            self.assertLessEqual(capped["timeout"], 30)
            self.assertFalse(capped["save_blend"])
            # Sofortiger Zweitaufruf -> Rate-Limit!
            with self.assertRaises(RuntimeError):
                apply_guest_blender_caps(
                    anon, samples=1, device="CPU", resolution_pct=100, frame_start=1, frame_end=1,
                    timeout=30, script_code="import bpy", assets_zip=None, trace=[],
                )
        finally:
            release_anon_slot(anon)

        hf_guest = rc.resolve_actor(profile=_profile("777", "some_guest"))
        capped_hf = apply_guest_blender_caps(
            hf_guest, samples=128, device="OPTIX", resolution_pct=200, frame_start=1, frame_end=5,
            timeout=600, script_code="import bpy", assets_zip=None, trace=[],
        )
        self.assertEqual(capped_hf["samples"], 32)
        self.assertEqual(capped_hf["max_pixels"], 512)
        self.assertEqual(capped_hf["timeout"], 20)

    def test_job_registry_isolation_attach_and_stop(self) -> None:
        from jobregistry import attach_job, list_jobs_for, register_job, stop_job, update_job

        owner_oauth = rc.resolve_actor(profile=_profile("1001", "example_author"))
        owner_agent = rc.resolve_actor(request=_FakeRequest(headers={"X-Agent-Owner-Key": "owner-test-key-§123!"}))
        guest = rc.resolve_actor(profile=_profile("888", "mallory"))
        logf = self.tmp / "job.log"
        logf.write_text("rendering frame 1\n", "utf-8")
        register_job("job_owner_1", owner_agent, "blender_render", title="agent job", log_paths=[str(logf)])
        update_job("job_owner_1", pct=42.0, detail="Sample 4/10")

        # Browser-Owner sieht den vom Agenten gestarteten Job!
        self.assertEqual(len(list_jobs_for(owner_oauth)), 1)
        att = attach_job("job_owner_1", owner_oauth)
        self.assertTrue(att["ok"])
        self.assertIn("rendering frame 1", att["log"])

        # Gast sieht & stoppt ihn NICHT!
        self.assertEqual(list_jobs_for(guest), [])
        self.assertFalse(attach_job("job_owner_1", guest)["ok"])
        self.assertFalse(stop_job("job_owner_1", guest)["ok"])
        reasons = [e["reason"] for e in rc.recent_audit()]
        self.assertIn("foreign_or_unknown_job", reasons)

    def test_timeout_kills_entire_process_group(self) -> None:
        import psutil
        from workers import ManagedProcess

        job = self.tmp / "job_to"
        job.mkdir()
        pid_file = job / "gc.pid"
        mp = ManagedProcess(
            ["bash", "-c", f"echo before_timeout; sleep 60 & echo $! > {pid_file}; wait"],
            str(job), {"PATH": "/usr/bin:/bin"}, timeout=1, log_dir=job, collect_metrics=True,
        )
        while mp.poll_sample():
            if pid_file.exists():
                time.sleep(0.1)
                mp.poll_sample()
                break
            time.sleep(0.05)
        res = mp.finish()
        self.assertTrue(res["timed_out"])
        self.assertEqual(res["returncode"], 124)
        self.assertIn("before_timeout", res["stdout"])
        gc_pid = int(pid_file.read_text().strip())
        if psutil.pid_exists(gc_pid):
            self.assertEqual(psutil.Process(gc_pid).status(), psutil.STATUS_ZOMBIE)


class TestMailboxAndDynamicModels(BaseSandboxCase):
    def test_mailbox_flow_auth_binding_and_limits(self) -> None:
        import mailbox

        owner = rc.resolve_actor(profile=_profile("1001", "example_author"))
        guest = rc.resolve_actor()
        self.assertFalse(mailbox.propose_job({"worker": "w1", "ops": []}, guest)["ok"])
        prop = mailbox.propose_job({"worker": "w1", "ops": [{"op": "write", "path": "a.txt", "content": "hi"}]}, owner)
        self.assertTrue(prop["ok"])
        pid = prop["proposal_id"]

        # Worker-Mismatch beim Signierten Envelope -> abgelehnt
        bad_env = {"job": {"id": pid, "worker": "other", "exp": time.time() + 60, "ops": []}, "signature": "c2ln"}
        self.assertFalse(mailbox.submit_signed_envelope(pid, bad_env, owner)["ok"])
        good_env = {"job": {"id": pid, "worker": "w1", "exp": time.time() + 60, "ops": [{"op": "write", "path": "a.txt", "content": "hi"}]}, "signature": "c2ln"}
        self.assertTrue(mailbox.submit_signed_envelope(pid, good_env, owner)["ok"])

        self.assertFalse(mailbox.require_worker_auth(_FakeRequest(headers={"Authorization": "Bearer wrong"})))
        self.assertTrue(mailbox.require_worker_auth(_FakeRequest(headers={"Authorization": "Bearer worker-secret-token-987654"})))
        polled = mailbox.poll_signed_job("w1", wait_s=0)
        self.assertEqual(polled["envelope"]["job"]["id"], pid)
        self.assertEqual(mailbox.poll_signed_job("w1", wait_s=0)["status"], "empty")
        rep = mailbox.report_job_result(pid, "executed", job_sha256=hashlib.sha256(rc.canonical_json(good_env["job"])).hexdigest(), receipt={"ok": True})
        self.assertTrue(rep["ok"])
        rec = mailbox.get_proposal(pid, owner)["record"]
        self.assertEqual(rec["state"], "executed")
        too_big = {"worker": "w1", "blob": "x" * (mailbox.MAX_ENVELOPE_BYTES + 10)}
        self.assertFalse(mailbox.propose_job(too_big, owner)["ok"])

    def test_dynamic_inspect_model_live_hub_metadata(self) -> None:
        """Kein Gewichts-Download – liest nur model_index.json + Dateigrößen vom öffentlichen Hub."""
        from models import inspect_model

        if os.environ.get("AW_SKIP_NETWORK") == "1":
            self.skipTest("Netzwerk deaktiviert")
        try:
            img = inspect_model("stabilityai/sdxl-turbo", force_refresh=True)
            self.assertEqual(img.modality, "image")
            self.assertEqual(img.pipeline_class, "StableDiffusionXLPipeline")
            self.assertGreater(img.weight_bytes, 5_000_000_000)
            self.assertFalse(img.owner_only)

            vid = inspect_model("Wan-AI/Wan2.1-T2V-1.3B-Diffusers", force_refresh=True)
            self.assertEqual(vid.modality, "video")
            self.assertIn("Wan", vid.pipeline_class)
        except Exception as exc:  # Offline-Umgebung ohne Hub-Zugriff -> sauber skippen statt falsch negativ
            if type(exc).__name__ in {"OfflineModeIsEnabled", "LocalEntryNotFoundError", "ConnectError", "ReadTimeout"}:
                self.skipTest(f"Hub offline: {type(exc).__name__}")
            raise


class TestGradioBuildApiContractAndGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app_tmp = tempfile.TemporaryDirectory(prefix="aw_app_")
        cls.env = {
            "SPACE_DEBUG_MODE": "false",
            "SHOWCASE_MODE": "auto",
            "SHOW_USER_INSTANCE_IN_UI": "false",
            "AGENT_ALLOW_GPU": "1",
            "AGENT_OWNER_KEY": "owner-test-key-§123!",
            "AGENT_WORKER_TOKEN": "worker-secret-token-987654",
            "SPACE_AUTHOR_NAME": "example_author",
            "HF_SPACE_ID": "example_author/workstation",
            "AGENT_MOUNT_PATH": str(Path(cls.app_tmp.name) / "data"),
            "AGENT_PUBLIC_MOUNT_PATH": str(Path(cls.app_tmp.name) / "public_files"),
            "AGENT_WORK_DIR": str(Path(cls.app_tmp.name) / "work"),
            "AGENT_LOCAL_DIR": str(Path(cls.app_tmp.name) / "local"),
        }
        import storage

        storage._STORE_SINGLETON = None
        rc.bootstrap_from_env(cls.env)
        Path(cls.app_tmp.name, "data").mkdir(parents=True, exist_ok=True)
        Path(cls.app_tmp.name, "public_files").mkdir(parents=True, exist_ok=True)
        # Gradio 6.33 liest OIDC-Werte EINMAL beim Import von `gradio.oauth` in Modulkonstanten (Z. 17–20)
        # und verlangt sie bei `get_space() is not None` bereits beim Blocks-Exit (`attach_oauth`).
        # Im echten Space-Hauptprozess belegt HF sie vor Import; im Test-Subprozess patchen wir nur leere Konstanten.
        import gradio.oauth as _gr_oauth

        cls._oauth_patch = mock.patch.multiple(
            _gr_oauth,
            OAUTH_CLIENT_ID=getattr(_gr_oauth, "OAUTH_CLIENT_ID", None) or "offline-test-client-id",
            OAUTH_CLIENT_SECRET=getattr(_gr_oauth, "OAUTH_CLIENT_SECRET", None) or "offline-test-secret-do-not-use",
            OAUTH_SCOPES=getattr(_gr_oauth, "OAUTH_SCOPES", None) or "openid profile",
            OPENID_PROVIDER_URL=getattr(_gr_oauth, "OPENID_PROVIDER_URL", None) or "https://huggingface.co/oauth",
            create=True,
        )
        cls._oauth_patch.start()
        import app as app_mod

        cls.app = app_mod
        # Private Werte in den Server-State legen, um zu beweisen, dass sie NICHT im initialen demo.config leaken!
        cls.app.STATE["cfg"]["image_model"] = "secret-owner-org/private-nsfw-checkpoint-v9"
        cls.app.STATE["cfg"]["favorite_models"] = ["secret-owner-org/private-nsfw-checkpoint-v9"]
        cls.app.STATE["cfg"]["bucket_prefix"] = "home/owner/private_client_acme"

    def setUp(self) -> None:
        import storage

        storage._STORE_SINGLETON = self.app.store
        rc.bootstrap_from_env(self.env)
        rc._AUDIT_BUFFER.clear()

    @classmethod
    def tearDownClass(cls) -> None:
        import storage

        try:
            cls.app.demo.close()
        except Exception:
            pass
        cls._oauth_patch.stop()
        storage._STORE_SINGLETON = None
        cls.app_tmp.cleanup()

    def test_initial_config_leaks_zero_private_owner_values(self) -> None:
        raw_cfg = json.dumps(self.app.demo.config, ensure_ascii=False)
        self.assertNotIn("private-nsfw-checkpoint-v9", raw_cfg)
        self.assertNotIn("private_client_acme", raw_cfg)
        self.assertNotIn("owner-test-key", raw_cfg)
        self.assertNotIn("/data/tools", raw_cfg)

    def test_queue_enabled_and_every_single_listener_guarded(self) -> None:
        self.assertTrue(getattr(self.app.demo, "enable_queue", False))
        unguarded = []
        gradio_internal = []
        for block_fn in self.app.demo.fns.values():
            fn = getattr(block_fn, "fn", None)
            if fn is None or hasattr(fn, "_guard_perm"):
                continue
            mod = getattr(inspect.getmodule(fn), "__name__", "") or ""
            name = getattr(fn, "__name__", repr(fn))
            # `gr.LoginButton` registriert in Gradio selbst `_check_login_status` (schaltet nur den
            # Login/Logout-Button um, kein App-Datenzugriff). JEDE andere ungeschützte Funktion schlägt fehl.
            if mod.startswith("gradio.") and name == "_check_login_status":
                gradio_internal.append(name)
                continue
            unguarded.append(f"{mod}.{name}")
        self.assertEqual(unguarded, [], f"Ungeschützte Gradio-Listener gefunden: {unguarded}")
        self.assertEqual(sorted(set(gradio_internal)), ["_check_login_status"])

    def test_api_info_excludes_injected_params_and_matches_client(self) -> None:
        info = self.app.demo.get_api_info()
        named = info.get("named_endpoints", {})
        self.assertGreaterEqual(len(named), 34, f"Endpoints: {sorted(named)}")
        for ep, spec in named.items():
            params = [p.get("parameter_name") for p in spec.get("parameters", [])]
            for injected in ("request", "profile", "_actor"):
                self.assertNotIn(injected, params, f"{ep} exponiert injizierten Parameter {injected}!")
        for zero in ("/list_jobs", "/sync_jobs", "/reload_settings", "/list_my_jobs"):
            self.assertEqual(len(named[zero]["parameters"]), 0, f"{zero} muss 0 Parameter haben!")

        expected = {
            "/health": ["session_unlock", "lang"],
            "/generate_image": ["prompt", "model_id", "negative_prompt", "width", "height", "steps", "guidance", "seed", "session_unlock", "confirm_gpu", "lang", "loras_json", "filter_name", "family_hint", "num_frames"],
            "/preload_model": ["model_id", "lang", "loras_json", "family_hint"],
            "/blender_render": ["script_code", "assets_zip", "samples", "device", "resolution_pct", "frame_start", "frame_end", "session_unlock", "confirm_gpu", "lang", "collect_metrics"],
            "/run_cpu": ["command", "files_zip", "timeout", "sync_prefix", "lang", "collect_metrics"],
            "/run_gpu": ["command", "files_zip", "timeout", "sync_prefix", "session_unlock", "confirm_gpu", "lang", "collect_metrics"],
            "/inspect_model": ["model_id", "family_hint"],
            "/attach_job": ["job_id"],
            "/stop_job": ["job_id", "confirm"],
            "/cleanup_storage": ["keep_last", "max_age_hours", "include_bucket", "confirm"],
            "/cleanup_public": ["prefix", "older_than_hours", "confirm"],
            "/publish_file": ["remote_path", "make_public"],
            "/list_tree": ["prefix", "depth"],
            "/showcase_content": ["step", "lang"],
            "/propose_job": ["proposal_json"],
            "/get_proposal": ["proposal_id"],
            "/submit_signed_envelope": ["proposal_id", "envelope_json"],
            "/poll_signed_job": ["worker", "wait_s"],
            "/report_job_result": ["proposal_id", "status", "job_sha256", "receipt_json"],
            "/save_settings": self.app.SETTING_KEYS,
            "/export_backup": self.app.SETTING_KEYS,
        }
        for ep, keys in expected.items():
            got = [p["parameter_name"] for p in named[ep]["parameters"]]
            self.assertEqual(got, keys, f"Signatur-Drift bei {ep}: {got} != {keys}")

    def test_gradio_positional_injection_and_spoofed_actor(self) -> None:
        """Gradio 6.33 füllt Defaults positional bis `_actor` auf (echter Browser-Fehler nach PR #5)."""
        import security_guard
        from storage import OWNER_ACTOR
        a = self.app
        guest = rc.resolve_actor()
        owner_profile = _profile("1001", "example_author")
        # Derselbe positional-Aufruf wie Gradio queueing: profile, request, _actor bereits in args.
        guest_load = a.on_load(None, None, guest)
        self.assertEqual(len(guest_load), len(a.load_outputs))
        # Ein vom Client eingeschleuster Owner-Actor darf das fehlende OAuth-Profil NICHT ersetzen.
        spoof_load = a.on_load(None, None, OWNER_ACTOR)
        self.assertFalse(spoof_load[9]["visible"])
        owner_load = a.on_load(owner_profile, None, guest)
        self.assertTrue(owner_load[9]["visible"])
        # Showcase-Listener wurde im selben Gradio-Stacktrace getroffen.
        sc_fn = next(bf.fn for bf in a.demo.fns.values() if getattr(bf.fn, "__name__", "") == "_sc_render")
        sc_result = sc_fn(0.0, "de", None, None, OWNER_ACTOR)
        self.assertEqual(len(sc_result), len(a.sc_outputs))

        @security_guard.guarded("owner", on_deny=lambda reason, actor: ("denied", reason))
        def normal(value: str, profile=None, request=None, _actor=None):
            return value, _actor.is_owner

        @security_guard.guarded("owner", on_deny=lambda reason, actor: ("denied", reason))
        def streaming(value: str, profile=None, request=None, _actor=None):
            yield value, _actor.is_owner

        self.assertEqual(normal("x", owner_profile, None, guest), ("x", True))
        self.assertEqual(normal("x", profile=owner_profile, request=None, _actor=guest), ("x", True))
        self.assertEqual(normal("x", None, None, OWNER_ACTOR), ("denied", "owner_only"))
        self.assertEqual(list(streaming("x", owner_profile, None, guest)), [("x", True)])
        self.assertEqual(list(streaming("x", None, None, OWNER_ACTOR)), [("denied", "owner_only")])
        self.assertEqual(normal("x", None, None, guest, _actor=guest), ("denied", "invalid_arguments"))

    def test_on_load_and_lang_change_output_arity(self) -> None:
        a = self.app
        guest_res = a.on_load(profile=None, request=None)
        owner_res = a.on_load(profile=_profile("1001", "example_author"), request=None)
        fallback_res = a._guest_load_fallback()
        lang_res = a.on_lang_change("en", False, 0, profile=None, request=None)
        deps = list(a.demo.config["dependencies"])
        n_load_out = len(a.load_outputs)
        load_bfns = [bf for bf in a.demo.fns.values() if getattr(getattr(bf, "fn", None), "__name__", "") == "on_load"]
        self.assertEqual(len(load_bfns), 1, "Genau ein demo.load(on_load)-Listener erwartet")
        self.assertEqual(len(load_bfns[0].outputs), n_load_out)
        load_deps = [d for d in deps if d.get("trigger_mode") is not None and "load" in json.dumps(d.get("targets", []))]
        if load_deps:  # zusätzlich gegen serialisiertes Config-Format prüfen, sofern target='load' exponiert ist
            self.assertEqual(len(load_deps[0]["outputs"]), n_load_out)
        self.assertEqual(len(guest_res), n_load_out)
        self.assertEqual(len(owner_res), n_load_out)
        self.assertEqual(len(fallback_res), n_load_out)
        # Guest: Tabs image/runner/settings (Index 9, 10, 12) müssen visible=False sein
        self.assertFalse(guest_res[9]["visible"])
        self.assertTrue(owner_res[9]["visible"])
        self.assertEqual(len(lang_res), len(a.lang_outputs))

    def test_browser_stop_uses_verified_actor_without_sending_real_signal(self) -> None:
        """Not-Aus-UI nutzt äußeren Guard, nicht einen zweiten API-Guard; kein echter Prozess wird gestoppt."""
        a = self.app
        bf = next(bf for bf in a.demo.fns.values() if getattr(getattr(bf, "fn", None), "__name__", "") == "_do_stop")
        fn = bf.fn
        profile = _profile("1001", "example_author")
        with mock.patch.object(a, "stop_job", return_value={"ok": True, "message": "[OK] stopped"}) as stop:
            msg, reset = fn("own-job", True, profile=profile, request=None)
            self.assertEqual(msg, "[OK] stopped")
            self.assertEqual(stop.call_args.args[0], "own-job")
            self.assertTrue(stop.call_args.args[1].is_owner)
            self.assertFalse(reset["value"])
            stop.reset_mock()
            self.assertIn("confirm=True", fn("own-job", False, profile=profile, request=None)[0])
            self.assertIn("Job-ID", fn("", True, profile=profile, request=None)[0])
            stop.assert_not_called()
            # Ein eingeschleuster Owner-Actor ohne OAuth bleibt Visitor; Registry prüft Eigentümerschaft.
            from storage import OWNER_ACTOR
            fn("own-job", True, profile=None, request=None, _actor=OWNER_ACTOR)
            self.assertFalse(stop.call_args.args[1].is_owner)
        dep = next(d for d in a.demo.config["dependencies"] if any(
            t[0] == a.stop_btn._id and t[1] == "click" for t in d.get("targets", [])
        ))
        self.assertFalse(dep["queue"])

    def test_blender_zero_frames_is_visible_error_even_with_exit_zero_and_long_log(self) -> None:
        """Exit 0 + kleines Script-ZIP != fertiges Bild (abgebrochener 2048-Sample-Render)."""
        a = self.app
        event = {
            "done": True, "result": {"returncode": 0, "timed_out": False, "threads": 16},
            "meta": {"uri": "hf://buckets/example_author/workstation/home/owner/blender/test/blender_output.zip",
                     "durable_prefix": "home/owner/blender/test", "duration_s": 266.2,
                     "requested_gpu_duration_s": 0, "ephemeral": False},
            "renders": [], "zip_path": Path(self.app_tmp.name) / "script_only.zip",
            "log": "Render was interrupted\n" + ("long log line\n" * 1500), "workarounds": [],
        }
        with mock.patch.object(a, "blender_render_job_stream", return_value=iter([event])), \
             mock.patch.object(a.store, "log_job") as log_job:
            out = list(a.ui_blender_render(
                "import bpy", None, 2048, "CPU", 100, 1, 1, False, False, "de", False,
                profile=_profile("1001", "example_author"), request=None,
            ))[-1]
        self.assertEqual(out[0], [])
        self.assertIsNotNone(out[1])  # Script-/Teildaten-ZIP bleibt herunterladbar
        self.assertTrue(out[2].startswith("[FEHLER] Kein Frame"), out[2][:200])
        self.assertIn("Renders: 0", out[2][:550])
        self.assertIn("Exit: 0", out[2][:550])
        self.assertEqual(log_job.call_args.args[1], "error")

    def test_denied_access_audited_without_payloads(self) -> None:
        a = self.app
        secret_prompt = "TOP_SECRET_CLIENT_PROMPT_XYZ_123"
        img_res = a.ui_generate_image(prompt=secret_prompt, profile=None, request=None)
        self.assertIsNone(img_res[0])
        self.assertNotIn(secret_prompt, img_res[2])
        run_evts = list(a.ui_run_cpu(command=f"echo {secret_prompt}", profile=None, request=None))
        self.assertNotIn(secret_prompt, run_evts[-1][1])
        poll = a.ui_poll_signed_job(worker="w1", request=_FakeRequest(headers={"Authorization": "Bearer wrong"}))
        self.assertFalse(poll["ok"])
        audit_txt = json.dumps(rc.recent_audit())
        self.assertNotIn(secret_prompt, audit_txt)
        self.assertNotIn("wrong", audit_txt.replace("bad_worker_token", ""))
        pub_res = a.ui_cleanup_public(prefix=f"gallery/{secret_prompt}", confirm=True, profile=None, request=None)
        self.assertIn("error", pub_res)
        self.assertNotIn(secret_prompt, json.dumps(pub_res))
        audit_txt = json.dumps(rc.recent_audit())
        self.assertNotIn(secret_prompt, audit_txt)
        handlers = {e["handler"] for e in rc.recent_audit()}
        self.assertIn("generate_image", handlers)
        self.assertIn("run_cpu", handlers)
        self.assertIn("poll_signed_job", handlers)
        self.assertIn("cleanup_public", handlers)

    def test_guest_health_and_files_showcase_only(self) -> None:
        a = self.app
        h = a.ui_health(profile=None, request=None)
        self.assertEqual(h["role"], "visitor")
        self.assertNotIn("config", h)
        self.assertNotIn("storage", h)
        from storage import PUBLIC_ROOT

        tree = a.ui_list_tree(prefix="", profile=None, request=None)
        self.assertTrue(all(PUBLIC_ROOT in str(x["path"]) for x in tree))
        denied_tree = a.ui_list_tree(prefix="home/owner/", profile=None, request=None)
        self.assertEqual(denied_tree, [])
        f_path, msg = a.ui_fetch_file("home/owner/config.json", profile=None, request=None)
        self.assertIsNone(f_path)
        self.assertTrue(msg.startswith("[LOCKED]"))


class TestClientAndI18n(unittest.TestCase):
    def test_i18n_parity_and_no_status_emojis(self) -> None:
        from i18n import STRINGS

        self.assertEqual(set(STRINGS["de"].keys()), set(STRINGS["en"].keys()))
        for lang, table in STRINGS.items():
            for k, v in table.items():
                for bad in ("✅", "❌", "⚠️"):
                    self.assertNotIn(bad, v, f"{lang}:{k}")

    def test_client_helpers_and_local_guards(self) -> None:
        import agent_client as ac

        parsed = ac.parse_trace_html('<ol><li><code>x</code> – did &amp; checked</li></ol>')
        self.assertEqual(parsed, [{"code": "x", "text": "did & checked"}])
        sc = ac.StudioClient(space_id="https://huggingface.co/spaces/foo/bar", owner_key="sec-key-123")
        self.assertNotIn("sec-key-123", repr(sc))
        payload = sc._settings_payload({"image_steps": 8})
        self.assertEqual(set(payload.keys()), set(ac.SAVE_SETTING_KEYS))
        self.assertNotIn("favorite_models", payload)
        for bad in ({"limit": 4}, {"width": 500}, {"timeout": 65}, {"keep_last": 0}):
            with self.assertRaises(ac.StudioClientError):
                sc._predict("/tm_snapshot", **bad)
        with self.assertRaises(ac.GPUApprovalRequired):
            sc.generate_image("test", session_unlock=True, confirm_gpu=False)
        with self.assertRaises(ac.StudioClientError):
            sc.stop_job("j1", confirm=False)
        with self.assertRaises(ac.StudioClientError):
            sc.cleanup_public("gallery/", older_than_hours=-1.0)
        self.assertIsNone(sc._client)

    def test_repo_hygiene_no_personal_ids_or_vendor_sdks(self) -> None:
        banned = tuple(s.lower() for s in ("Ali" + "brown", "Studio" + "2027", "Volkan" + "Sah", "arena" + "_client"))
        for p in REPO_ROOT.rglob("*"):
            if not p.is_file() or "__pycache__" in p.parts or p.suffix == ".zip":
                continue
            txt = p.read_text("utf-8", errors="ignore").lower()
            for b in banned:
                self.assertNotIn(b, txt, f"Persönlicher Bezeichner '{b}' in {p.relative_to(REPO_ROOT)}")


class TestBlenderLiveIfInstalled(BaseSandboxCase):
    def test_blender_reenforces_and_collects_user_render(self) -> None:
        from workers import blender_render_job_stream, find_blender

        if not find_blender():
            self.skipTest("Blender nicht installiert")
        base_scene = "import bpy\nsc = bpy.context.scene\nsc.render.resolution_x = 64\nsc.render.resolution_y = 64\nsc.cycles.samples = 999\n"
        job_a = self.tmp / "work" / "20260101_000000_blend_aaa111"
        job_a.mkdir(parents=True, exist_ok=True)
        ev_a = list(
            blender_render_job_stream(
                job_dir=job_a, script_code=base_scene + "sc.render.filepath = '/tmp/nowhere_aw/out_'\n",
                assets_zip=None, samples=1, device="CPU", resolution_pct=100, frame_start=1, frame_end=1, timeout=90,
            )
        )
        fin_a = ev_a[-1]
        self.assertEqual(fin_a["result"]["returncode"], 0, fin_a["log"])
        self.assertTrue(fin_a["renders"][0].is_relative_to(job_a / "renders"))

        job_b = self.tmp / "work" / "20260101_000001_blend_bbb222"
        job_b.mkdir(parents=True, exist_ok=True)
        code_b = base_scene + f"sc.cycles.samples = 1\nsc.render.filepath = {str(job_b / 'my_own')!r}\nbpy.ops.render.render(write_still=True)\n"
        ev_b = list(
            blender_render_job_stream(
                job_dir=job_b, script_code=code_b, assets_zip=None, samples=4, device="CPU",
                resolution_pct=100, frame_start=1, frame_end=1, timeout=90,
            )
        )
        fin_b = ev_b[-1]
        self.assertEqual(fin_b["result"]["returncode"], 0, fin_b["log"])
        self.assertEqual(len(fin_b["renders"]), 1)
        self.assertIn("skip_duplicate_render", [s["code"] for s in fin_b["workarounds"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
