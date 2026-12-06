import pytest
from fastapi.testclient import TestClient

from app.modules.optimization.presentation.admission_gate import ADMISSION_PATHS, optimization_admissions_open
from main import app


@pytest.mark.parametrize(('dyno', 'configured', 'expected'), [
    (None, None, False), ('web.1', None, False), ('', None, False),
    ('web.1', 'closed', False), ('web.1', 'open', True),
    (None, '', False), (None, 'OPEN', False), (None, ' opened ', False),
])
def test_admission_flag_fails_closed(monkeypatch, dyno, configured, expected):
    for key, value in (('DYNO', dyno), ('NEWGLASS_OPTIMIZATION_ADMISSIONS', configured)):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    assert optimization_admissions_open() is expected


def test_all_optimization_posts_are_accounted_for():
    mutation_paths = {
        route.path for route in app.routes
        if route.path.startswith('/api/optimization/') and 'POST' in getattr(route, 'methods', set())
    }
    assert mutation_paths == ADMISSION_PATHS | {
        '/api/optimization/runs/{id_optimizacion}/confirm',
        '/api/optimization/comparisons/{comparison_id}/confirm',
        '/api/optimization/comparisons/{comparison_id}/release',
        '/api/optimization/comparisons-v2/{comparison_id}/confirm',
        '/api/optimization/comparisons-v2/{comparison_id}/release',
        '/api/optimization/comparisons-v2/{comparison_id}/cancel',
    }


@pytest.mark.parametrize('path', sorted(ADMISSION_PATHS))
def test_direct_host_denies_admission_before_routing_and_preserves_cors(monkeypatch, path):
    monkeypatch.setenv('NEWGLASS_OPTIMIZATION_ADMISSIONS', 'closed')
    client = TestClient(app, base_url='https://newglass.example.invalid', root_path='/mounted')
    origin = 'http://localhost:5173'
    response = client.post(f'/mounted{path}/', content=b'{', headers={
        'Origin': origin, 'Content-Type': 'application/json',
    }, follow_redirects=False)
    assert response.status_code == 503
    assert response.json()['detail']['code'] == 'OPTIMIZATION_ADMISSIONS_CLOSED'
    assert response.json()['detail']['request_accepted'] is False
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['access-control-allow-origin'] == origin
    assert response.headers['x-frame-options'] == 'DENY'


def test_closed_mode_preserves_docs_and_keeps_recovery_authenticated(monkeypatch):
    monkeypatch.setenv('NEWGLASS_OPTIMIZATION_ADMISSIONS', 'invalid')
    client = TestClient(app)
    for path in ('/health/live', '/docs', '/redoc', '/openapi.json'):
        assert client.get(path).status_code == 200
    assert client.get('/api/optimization/comparisons-v2/1/progress').status_code == 401
    assert client.post('/api/optimization/comparisons-v2/1/cancel', json={}).status_code == 401
