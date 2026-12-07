"""Ejecuta comprobaciones HTTP defensivas en una instancia descartable.

Un informe pasivo de ZAP se puede adjuntar como resumen de conteos. El script
no toma URLs de entrada, no inicia escaneos y nunca envía cuentas a un proxy.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
from secrets import token_urlsafe
import sys

from fastapi.testclient import TestClient

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.isolated_qa import OPERATOR, isolated_app


def summarize_passive_report(path: Path):
    data = json.loads(path.read_text(encoding="utf-8"))
    counts = Counter()
    for site in data.get("site", []):
        for alert in site.get("alerts", []):
            risk = str(alert.get("riskcode", ""))
            if risk in {"0", "1", "2", "3"}:
                counts[risk] += 1
    return dict(sorted(counts.items()))


def run_audit():
    password = token_urlsafe(24)
    checks = []

    def expect(label, response, status):
        checks.append({"check": label, "expected": status, "actual": response.status_code,
                       "passed": response.status_code == status})

    with isolated_app(password) as app, TestClient(app) as client:
        expect("live", client.get("/health/live"), 200)
        expect("ready", client.get("/health/ready"), 200)
        expect("sesión requerida", client.get("/api/auth/me"), 401)
        login = client.post("/api/auth/login", json={"username": OPERATOR, "password": password})
        expect("sesión sintética de operario", login, 200)
        if login.status_code == 200:
            auth = {"Authorization": "Bearer " + login.json()["access_token"]}
            expect("lectura de identidad propia", client.get("/api/auth/me", headers=auth), 200)
            expect("usuarios restringidos", client.get("/api/users", headers=auth), 403)
        for label, path in (("Swagger", "/docs"), ("ReDoc", "/redoc")):
            response = client.get(path)
            expect(label, response, 200)
            csp = response.headers.get("content-security-policy", "")
            checks.append({"check": label + " CSP", "passed": "frame-ancestors 'none'" in csp
                           and "script-src 'nonce-" in csp})

    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--passive-report", type=Path, help="Informe JSON pasivo de ZAP generado por separado")
    args = parser.parse_args()
    checks = run_audit()
    output = {"environment": "local-disposable-postgresql", "checks": checks}
    if args.passive_report:
        output["passive_zap_risk_counts"] = summarize_passive_report(args.passive_report)
    print(json.dumps(output, ensure_ascii=True, indent=2))
    raise SystemExit(0 if all(check["passed"] for check in checks) else 1)


if __name__ == "__main__":
    main()
