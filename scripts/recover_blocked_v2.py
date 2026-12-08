"""Offline recovery command. Use only with a separately authorized, signed receipt."""
import argparse
from functools import partial
import os
from pathlib import Path
import json
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inspect", type=int, metavar="COMPARISON_ID")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--signature", type=Path)
    options = parser.parse_args()
    if options.apply and (options.evidence is None or options.signature is None):
        parser.error("--apply requires --evidence and --signature")
    try:
        os.environ["PYTHON_DOTENV_DISABLED"] = "1"
        from sqlalchemy import text
        from app.models import OptimizationWorkerAttempt, OptimizationWorkerJob
        from app.modules.optimization.infrastructure.comparison_v2_uow import SqlComparisonPersistenceUnitOfWork
        from app.modules.optimization.infrastructure.recovery_authorization import attempt_fingerprint, close_authorized_attempt
        from app.shared.database.session import SessionLocal

        if options.inspect is not None:
            with SessionLocal.begin() as session:
                session.execute(text("SET TRANSACTION READ ONLY"))
                job = session.get(OptimizationWorkerJob, options.inspect)
                if job is None or job.state != "RECOVERY_BLOCKED" or job.kind != "V2":
                    raise ValueError("Expected blocked V2 job")
                attempt = session.get(OptimizationWorkerAttempt, (job.comparison_id, job.generation))
                if attempt is None or attempt.closed_at is not None or attempt.owner_token != job.owner_token:
                    raise ValueError("Mismatch in the open attempt")
                print(json.dumps(dict(comparison_id=job.comparison_id, generation=job.generation,
                                      attempt_sha256=attempt_fingerprint(attempt), scope=attempt.owner_scope,
                                      platform=attempt.platform_identity, last_heartbeat=job.heartbeat_at.isoformat())))
            return 0
        key = Path(os.environ["NEWGLASS_RECOVERY_PUBLIC_KEY_FILE"])
        with options.evidence.open("rb") as statement, options.signature.open("rb") as signature:
            result = close_authorized_attempt(partial(SqlComparisonPersistenceUnitOfWork, SessionLocal),
                                              statement.read(4097), signature.read(65), key)
    except Exception as error:
        print(f"Recovery rejected ({getattr(error, 'code', type(error).__name__)})", file=sys.stderr)
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
