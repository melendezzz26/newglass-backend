import json
import time
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from starlette.routing import Host, Mount

from app.modules.optimization.presentation.admission_gate import ADMISSION_PATHS, OptimizationAdmissionGate, optimization_admissions_open
from app.modules.optimization.presentation.comparison_v2_routes import start as start_v2
from app.shared.security import create_access_token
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


def effective_optimization_posts(routes, prefix=''):
    # FastAPI 0.141.1 resolves includes, prefixes and include_in_schema through
    # route contexts. OpenAPI alone would miss registered hidden operations.
    for route in iter_route_contexts(routes):
        original = route.original_route
        if isinstance(original, (Host, Mount)):
            mounted = getattr(route, 'starlette_route', None) or original
            yield from effective_optimization_posts(mounted.routes, prefix + (route.path or ''))
        elif 'POST' in (route.methods or ()):
            path = prefix + route.path_format
            if path.startswith('/api/optimization/'):
                yield path, route.include_in_schema


def test_all_optimization_posts_are_accounted_for():
    documented = {
        path for path, operations in app.openapi()['paths'].items()
        if path.startswith('/api/optimization/') and 'post' in operations
    }
    registered = list(effective_optimization_posts(app.routes))
    visible = {path for path, included in registered if included}
    hidden = {path for path, included in registered if not included}
    assert not hidden, f'Undocumented optimization POST routes: {sorted(hidden)}'
    assert visible == documented
    assert len(registered) == len(visible), 'Ambiguous duplicate optimization POST paths'
    assert visible == ADMISSION_PATHS | {
        '/api/optimization/runs/{id_optimizacion}/confirm',
        '/api/optimization/comparisons/{comparison_id}/confirm',
        '/api/optimization/comparisons/{comparison_id}/release',
        '/api/optimization/comparisons-v2/{comparison_id}/confirm',
        '/api/optimization/comparisons-v2/{comparison_id}/release',
        '/api/optimization/comparisons-v2/{comparison_id}/cancel',
        # Supervisión: liberar no admite trabajo nuevo, así que no pasa por la compuerta.
        '/api/optimization/admin/comparisons/{comparison_id}/release-blocked',
        '/api/optimization/admin/comparisons/{comparison_id}/release-orders',
    }


def test_inventory_detects_hidden_nested_operations():
    fixture_app = FastAPI()
    parent = APIRouter(prefix='/api')
    child = APIRouter(prefix='/optimization')

    @child.post('/hidden', include_in_schema=False)
    def hidden():
        return {'registered': True}

    parent.include_router(child)
    fixture_app.include_router(parent)
    assert '/api/optimization/hidden' not in fixture_app.openapi()['paths']
    assert list(effective_optimization_posts(fixture_app.routes)) == [('/api/optimization/hidden', False)]
    assert TestClient(fixture_app).post('/api/optimization/hidden').json() == {'registered': True}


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


def test_acceptance_applies_only_to_scoped_signed_actors_and_v2(monkeypatch):
    monkeypatch.setenv('NEWGLASS_OPTIMIZATION_ADMISSIONS', 'acceptance')
    monkeypatch.setenv('NEWGLASS_OPTIMIZATION_ACCEPTANCE_SCOPE', json.dumps({
        'expires_at': int(time.time()) + 90, 'users': {'100': [41, 42]},
    }))
    api = FastAPI()
    api.add_middleware(OptimizationAdmissionGate)

    @api.post('/api/optimization/comparisons-v2')
    def scoped(request: Request):
        return sorted(request.state.optimization_acceptance_orders)

    client = TestClient(api)
    scoped_headers = {'Authorization': 'Bearer ' + create_access_token(100, 'Z00000100', 'Operario')}
    other_headers = {'Authorization': 'Bearer ' + create_access_token(101, 'Z00000101', 'Administrador')}
    for path in ADMISSION_PATHS - {'/api/optimization/comparisons-v2'}:
        assert client.post(path, headers=scoped_headers).status_code == 503
    path = '/api/optimization/comparisons-v2'
    assert client.post(path, headers=other_headers).status_code == 503
    assert client.post(path, headers={'Authorization': 'Bearer unsigned'}).status_code == 503
    assert client.post(path, headers=scoped_headers).json() == [41, 42]
    monkeypatch.setenv('NEWGLASS_OPTIMIZATION_ADMISSIONS', 'closed')
    assert client.post(path, headers=scoped_headers).status_code == 503


@pytest.mark.parametrize('expires', [-1, 7201])
def test_acceptance_rejects_invalid_windows(monkeypatch, expires):
    monkeypatch.setenv('NEWGLASS_OPTIMIZATION_ADMISSIONS', 'acceptance')
    monkeypatch.setenv('NEWGLASS_OPTIMIZATION_ACCEPTANCE_SCOPE', json.dumps({
        'expires_at': int(time.time()) + expires, 'users': {'100': [41]},
    }))
    response = TestClient(app).post('/api/optimization/comparisons-v2', headers={
        'Authorization': 'Bearer ' + create_access_token(100, 'Z00000100', 'Operario'),
    }, json={'order_ids': [41]})
    assert response.status_code == 503
    assert response.json()['detail']['request_accepted'] is False


def test_v2_rejects_orders_outside_scope_before_calling_coordinator():
    with pytest.raises(HTTPException) as blocked:
        start_v2(SimpleNamespace(order_ids=[41, 43]),
                 SimpleNamespace(state=SimpleNamespace(optimization_acceptance_orders=frozenset({41, 42}))),
                 Response(), 'synthetic-key', user=SimpleNamespace(user_id=100), uow=None, coordinator=None)
    assert blocked.value.status_code == 503
    assert blocked.value.detail['request_accepted'] is False
