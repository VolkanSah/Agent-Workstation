"""Proposal-Mailbox im Space für das lokale Approval-/Worker-Modell (KEIN PRIVKEY auf dem Space!).

Vertrauensgrenze / Warum:
- Der Space ist semi-trusted Compute + Mailbox. Ein kompromittierter Space darf NIEMALS lokale Dateien
  auf dem Rechner des Users verändern können. Deshalb liegen hier weder Privkeys noch Signatur-Logik,
  die lokale Writes autorisieren könnten.
- Ablauf:
  1. Agent (Owner) legt via `propose_job` einen Vorschlag ab (max. MAX_ENVELOPE_BYTES).
  2. Lokales Approval-Tool holt den Vorschlag (`get_proposal`, Owner-only), zeigt lokal den Unified-Diff
     gegen das echte Dateisystem, der User prüft und signiert LOKAL mit Ed25519 (`PRIVKEY` lokal!).
  3. Signiertes Envelope wird via `submit_signed_envelope` (Owner-only) bereitgelegt.
  4. Lokaler Worker pollt mit `AGENT_WORKER_TOKEN` (`poll_signed_job`), verifiziert lokal gegen `PUBKEY`
     (Domain, sub/worker, iat/exp, Nonce/Replay, dir_fd-Pfade, Selbstschutz-Denylist) und wendet atomar an.
  5. Worker meldet Status + sha256 + optionales Worker-signiertes Execution-Receipt (`report_job_result`).
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from runtime_config import Actor, canonical_json, get_secrets, scrub
from storage import OWNER_ACTOR, get_store

MAX_ENVELOPE_BYTES = 1_000_000  # 1 MB Gesamtgröße pro Proposal/Envelope (Schutz vor RAM-/Bucket-Spam)
MAX_QUEUE_ITEMS = 50
_WORKER_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

_LOCK = threading.Condition()
_ITEMS: dict[str, dict[str, Any]] = {}  # proposal_id -> record


def _bearer(request: Any) -> str:
    headers = getattr(request, "headers", None) or {}
    try:
        auth = str(dict(headers).get("authorization") or dict(headers).get("Authorization") or "")
    except Exception:  # noqa: BLE001
        auth = ""
    return auth[7:].strip() if auth.lower().startswith("bearer ") else ""


def require_worker_auth(request: Any) -> bool:
    return get_secrets().verify_worker_token(_bearer(request))


def _dir_for(proposal_id: str) -> str:
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "", proposal_id)[:64]
    return f"agent/mailbox/{safe_id}"


def _prune_locked() -> None:
    if len(_ITEMS) <= MAX_QUEUE_ITEMS:
        return
    done_first = sorted(_ITEMS.items(), key=lambda kv: (kv[1]["state"] not in {"executed", "failed", "rejected", "expired"}, kv[1]["created_at"]))
    for pid, _ in done_first[: len(_ITEMS) - MAX_QUEUE_ITEMS]:
        _ITEMS.pop(pid, None)


def propose_job(proposal: dict[str, Any], actor: Actor) -> dict[str, Any]:
    if not actor.can_admin:
        return {"ok": False, "error": "[LOCKED] Nur Owner/Agenten dürfen Proposals anlegen / owner only."}
    if not isinstance(proposal, dict):
        return {"ok": False, "error": "proposal muss ein JSON-Objekt sein / must be an object."}
    worker = str(proposal.get("worker") or "")
    if not _WORKER_ID_RE.fullmatch(worker):
        return {"ok": False, "error": "Ungültige worker-ID / invalid worker id."}
    raw = canonical_json(proposal)
    if len(raw) > MAX_ENVELOPE_BYTES:
        return {"ok": False, "error": f"Proposal zu groß ({len(raw)} > {MAX_ENVELOPE_BYTES} Bytes)."}
    pid = secrets.token_urlsafe(16)
    sha = hashlib.sha256(raw).hexdigest()
    rec = {
        "proposal_id": pid,
        "worker": worker,
        "state": "proposed",
        "created_at": time.time(),
        "proposal_sha256": sha,
        "proposal": proposal,
        "envelope": None,
        "result": None,
    }
    with _LOCK:
        _prune_locked()
        _ITEMS[pid] = rec
    try:
        get_store()._write_state_json(f"{_dir_for(pid)}/proposal.json", {"proposal_id": pid, "worker": worker, "proposal_sha256": sha, "proposal": proposal})
    except Exception:  # noqa: BLE001 – RAM-Queue bleibt trotzdem nutzbar
        pass
    return {"ok": True, "proposal_id": pid, "proposal_sha256": sha, "state": "proposed"}


def get_proposal(proposal_id: str, actor: Actor) -> dict[str, Any]:
    if not actor.can_admin:
        return {"ok": False, "error": "[LOCKED] Owner only."}
    with _LOCK:
        rec = _ITEMS.get(str(proposal_id))
        if rec is not None:
            return {"ok": True, "record": json.loads(json.dumps(rec))}
    # Fallback nach Space-Neustart aus dem Bucket lesen
    st = get_store()
    local = st.download_file(f"{_dir_for(proposal_id)}/proposal.json", Path(st.config_file).parent / f"mb_{proposal_id}.json", actor=OWNER_ACTOR)
    if local is None:
        return {"ok": False, "error": "Proposal nicht gefunden / not found."}
    data = json.loads(local.read_text("utf-8"))
    with _LOCK:
        rec = {
            "proposal_id": data["proposal_id"],
            "worker": data["worker"],
            "state": "proposed",
            "created_at": time.time(),
            "proposal_sha256": data["proposal_sha256"],
            "proposal": data["proposal"],
            "envelope": None,
            "result": None,
        }
        _ITEMS[data["proposal_id"]] = rec
    return {"ok": True, "record": json.loads(json.dumps(rec))}


def list_proposals(actor: Actor) -> dict[str, Any]:
    if not actor.can_admin:
        return {"ok": False, "error": "[LOCKED] Owner only."}
    with _LOCK:
        items = [
            {k: v for k, v in rec.items() if k not in {"proposal", "envelope"}}
            for rec in sorted(_ITEMS.values(), key=lambda r: -r["created_at"])
        ]
    return {"ok": True, "items": items}


def submit_signed_envelope(proposal_id: str, envelope: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """Legt das lokal signierte Envelope ab. Prüft Struktur & Bindung an proposal_id – signiert wird NIE hier!"""
    if not actor.can_admin:
        return {"ok": False, "error": "[LOCKED] Owner only."}
    raw = canonical_json(envelope)
    if len(raw) > MAX_ENVELOPE_BYTES + 4096:
        return {"ok": False, "error": "Envelope zu groß / envelope too large."}
    job = envelope.get("job") if isinstance(envelope, dict) else None
    sig = envelope.get("signature") if isinstance(envelope, dict) else None
    if not isinstance(job, dict) or not isinstance(sig, str) or not sig:
        return {"ok": False, "error": "Envelope benötigt {'job': {...}, 'signature': '<base64>'}."}
    with _LOCK:
        rec = _ITEMS.get(str(proposal_id))
        if rec is None:
            return {"ok": False, "error": "Unbekannte proposal_id."}
        if rec["state"] != "proposed":
            return {"ok": False, "error": f"Proposal ist bereits im Zustand '{rec['state']}'."}
        if str(job.get("worker")) != rec["worker"]:
            return {"ok": False, "error": "Job.worker passt nicht zum Proposal / worker mismatch."}
        linked = job.get("proposal_id") or job.get("id")
        if linked and str(linked) != str(proposal_id):
            # Erlaube eigene Job-ID, verlange dann aber expliziten proposal_sha256-Bind-Hash
            if str(job.get("proposal_sha256") or "") != rec["proposal_sha256"]:
                return {"ok": False, "error": "Job ist weder per id noch per proposal_sha256 an das Proposal gebunden."}
        rec["state"] = "signed_ready"
        rec["envelope"] = json.loads(raw.decode("utf-8"))
        rec["job_sha256"] = hashlib.sha256(canonical_json(job)).hexdigest()
        _LOCK.notify_all()
    get_store()._write_state_json(f"{_dir_for(proposal_id)}/signed.json", rec["envelope"])
    return {"ok": True, "proposal_id": proposal_id, "state": "signed_ready", "job_sha256": rec["job_sha256"]}


def poll_signed_job(worker: str, wait_s: float = 15.0) -> dict[str, Any]:
    if not _WORKER_ID_RE.fullmatch(str(worker or "")):
        return {"ok": False, "error": "Ungültige worker-ID."}
    # Long-Poll auf max. 20 s deckeln, damit Gradio-Queue/Proxy-Timeouts (30–60 s) sauber eingehalten werden.
    deadline = time.monotonic() + max(0.0, min(20.0, float(wait_s or 0.0)))
    with _LOCK:
        while True:
            for rec in sorted(_ITEMS.values(), key=lambda r: r["created_at"]):
                if rec["worker"] == worker and rec["state"] == "signed_ready" and rec["envelope"] is not None:
                    rec["state"] = "dispatched"
                    return {"ok": True, "proposal_id": rec["proposal_id"], "envelope": rec["envelope"]}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {"ok": True, "status": "empty"}
            _LOCK.wait(timeout=min(1.0, remaining))


def report_job_result(proposal_id: str, status: str, job_sha256: str = "", receipt: dict[str, Any] | None = None) -> dict[str, Any]:
    allowed_states = {"executed", "failed", "rejected"}
    if status not in allowed_states:
        return {"ok": False, "error": "status muss executed|failed|rejected sein."}
    receipt_raw = canonical_json(receipt) if receipt is not None else b""
    if len(receipt_raw) > 256_000:
        return {"ok": False, "error": "Receipt zu groß (> 250 KB)."}
    with _LOCK:
        rec = _ITEMS.get(str(proposal_id))
        if rec is None:
            return {"ok": False, "error": "Unbekannte proposal_id."}
        expected_hash = rec.get("job_sha256") or ""
        if job_sha256 and expected_hash and job_sha256 != expected_hash:
            return {"ok": False, "error": "job_sha256 stimmt nicht mit dem ausgelieferten Envelope überein."}
        rec["state"] = status
        rec["result"] = {"status": status, "job_sha256": scrub(job_sha256), "ts": time.time(), "receipt": receipt}
    get_store()._write_state_json(f"{_dir_for(proposal_id)}/result.json", rec["result"])
    return {"ok": True, "proposal_id": proposal_id, "state": status}
