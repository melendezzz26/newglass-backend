"""Verify independent closure evidence before invoking the normal V2 transaction."""
from base64 import b64encode
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from app.models import OptimizationWorkerAttempt, OptimizationWorkerJob
from ..application.errors import RunError
from .worker_jobs import RecoveredClaim
from .worker_recovery import finish_recovered_v2, matching_attempt


def attempt_fingerprint(attempt):
    immutable = dict(comparison=attempt.comparison_id, generation=attempt.generation,
                     owner=attempt.owner_token, linux_identity=attempt.owner_identity,
                     scope=attempt.owner_scope, platform=attempt.platform_identity,
                     started_at=attempt.started_at.astimezone(timezone.utc).isoformat())
    return sha256(json.dumps(immutable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def read_authorization(statement, signature, trust_key):
    """OpenSSL verifies the exact bytes, with a separately provisioned Ed25519 key."""
    if not 0 < len(statement) <= 4096 or len(signature) != 64:
        raise ValueError("Invalid closure evidence size")
    openssl = shutil.which("openssl")
    if not openssl:
        raise ValueError("OpenSSL is required for closure evidence verification")
    key_bytes = Path(trust_key).read_bytes()
    with tempfile.TemporaryDirectory(prefix="newglass-closure-") as temporary:
        message = Path(temporary) / "evidence.json"
        proof = Path(temporary) / "signature"
        pinned_key = Path(temporary) / "public.pem"
        message.write_bytes(statement)
        proof.write_bytes(signature)
        pinned_key.write_bytes(key_bytes)
        result = subprocess.run([openssl, "pkeyutl", "-verify", "-pubin", "-inkey", str(pinned_key),
                                 "-rawin", "-in", str(message), "-sigfile", str(proof)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=5, check=False)
    if result.returncode:
        raise ValueError("Closure evidence signature was rejected")

    data = json.loads(statement)
    fields = {"version", "comparison_id", "generation", "attempt_sha256", "terminated_at", "issued_at",
              "authority_ref", "authorization_ref", "operator", "reason", "boundary", "source"}
    if not isinstance(data, dict) or data.keys() != fields or data["version"] != 1:
        raise ValueError("Invalid closure evidence format")
    for field in ("comparison_id", "generation"):
        if type(data[field]) is not int or data[field] < 1:
            raise ValueError("Invalid attempt identity")
    for field in ("operator", "reason", "authority_ref", "authorization_ref"):
        if not isinstance(data[field], str) or not 0 < len(data[field].strip()) <= 250:
            raise ValueError("Missing operational authorization or evidence")
    if (data["boundary"] != "ENTIRE_PROCESS_CONTAINER"
            or data["source"] not in ("PROVIDER_TERMINATION", "LINUX_PID_NAMESPACE")):
        raise ValueError("Evidence does not attest the complete execution boundary")
    terminated_at = datetime.fromisoformat(data["terminated_at"])
    issued_at = datetime.fromisoformat(data["issued_at"])
    if (terminated_at.tzinfo is None or issued_at.tzinfo is None
            or not terminated_at <= issued_at <= datetime.now(timezone.utc)):
        raise ValueError("Invalid closure evidence timestamps")
    return data, terminated_at, sha256(statement).hexdigest(), sha256(key_bytes).hexdigest()


def close_authorized_attempt(unit_of_work, statement, signature, trust_key):
    evidence, terminated_at, digest, key_digest = read_authorization(statement, signature, trust_key)
    identifier, generation = evidence["comparison_id"], evidence["generation"]
    with unit_of_work() as tx:
        tx.comparisons_v2.lock_queue()
        tx.comparisons_v2._lock(identifier)
        current = tx.comparisons_v2.get(identifier)
        job = tx.session.get(OptimizationWorkerJob, identifier, with_for_update=True)
        attempt = tx.session.get(OptimizationWorkerAttempt, (identifier, generation), with_for_update=True)
        if (job is None or job.kind != "V2" or attempt is None
                or job.generation != generation or job.owner_token != attempt.owner_token
                or attempt_fingerprint(attempt) != evidence["attempt_sha256"]):
            raise RunError("STATE_CONFLICT", "La evidencia no corresponde al intento.")
        if (current.terminal and job.state == "TERMINAL" and attempt.closure == "ATTESTED_CONTAINER"
                and attempt.recovery_evidence and attempt.recovery_evidence["statement_sha256"] == digest):
            return "already_closed"
        if (job.state != "RECOVERY_BLOCKED" or not matching_attempt(current, attempt)
                or terminated_at < job.heartbeat_at
                or attempt.platform_identity is not None and evidence["source"] != "PROVIDER_TERMINATION"):
            raise RunError("RECOVERY_BLOCKED", "No se acredita el cierre del propietario anterior.")
        attempt.recovery_evidence = {**evidence, "statement_sha256": digest,
                                     "statement_base64": b64encode(statement).decode("ascii"),
                                     "signature_base64": b64encode(signature).decode("ascii"),
                                     "key_sha256": key_digest,
                                     "verified_at": datetime.now(timezone.utc).isoformat()}
        finish_recovered_v2(tx, identifier, RecoveredClaim(job.owner_token, generation), "ATTESTED_CONTAINER")
    return "closed"
