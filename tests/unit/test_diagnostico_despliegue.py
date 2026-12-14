"""El diagnóstico de despliegue explica sin conectarse los errores de configuración típicos."""
from scripts.diagnostico_despliegue import FALLA, OK, Report, check_environment

SECRET = "x" * 40


def _levels(report, topic):
    return [level for level, name, _ in report.rows if name == topic]


def test_supabase_direct_host_is_flagged_for_heroku(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres:pw@db.abcdef.supabase.co:5432/postgres")
    monkeypatch.setenv("SECRET_KEY", SECRET)
    report = Report()
    assert check_environment(report).startswith("postgresql+psycopg://")
    assert FALLA in _levels(report, "DATABASE_URL")


def test_missing_pages_origin_fails_only_on_a_dyno(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:5432/d")
    monkeypatch.setenv("SECRET_KEY", SECRET)
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    monkeypatch.delenv("DYNO", raising=False)
    report = Report()
    check_environment(report)
    assert _levels(report, "CORS_ORIGINS") == [OK]
    monkeypatch.setenv("DYNO", "web.1")
    report = Report()
    check_environment(report)
    assert _levels(report, "CORS_ORIGINS") == [FALLA]


def test_bounded_worker_without_verify_full_is_a_failure(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@aws-0-us-east-1.pooler.supabase.com:5432/postgres")
    monkeypatch.setenv("SECRET_KEY", SECRET)
    monkeypatch.setenv("NEWGLASS_BOUNDED_DYNO_WORKERS", "1")
    report = Report()
    check_environment(report)
    assert FALLA in _levels(report, "Worker")


def test_missing_database_url_is_reported_not_raised(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    report = Report()
    assert check_environment(report) is None
    assert report.failed


def test_activation_script_refuses_without_confirmation(monkeypatch, capsys):
    from scripts import activar_worker_v2

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:5432/d")
    monkeypatch.setattr("builtins.input", lambda _prompt: "no")
    assert activar_worker_v2.main([]) == 1
    assert "No se modificó nada" in capsys.readouterr().out
