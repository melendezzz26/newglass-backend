import pytest

from .postgres_support import new_database, temporary_postgres, upgrade


OLD_HEAD = 's2conc01a500'
HEAD = 's2sec02a001'
INTERNAL_TABLE = 'public.optimization_worker_jobs'
EVENT_SEQUENCE = 'public.optimization_scaling_event_id_seq'
COORDINATION_TABLES = (
    'optimization_progress_events', 'optimization_progress_streams', 'optimization_stock_protections',
    'optimization_worker_attempts', 'optimization_worker_jobs', 'optimization_worker_policy',
    'optimization_worker_slots', 'optimization_scaling_state', 'optimization_scaling_event',
)


@pytest.mark.parametrize('existing', [False, True])
def test_acl_is_restricted_on_fresh_install_and_upgrade(tmp_path, existing):
    with temporary_postgres(tmp_path) as pg, new_database(pg) as engine:
        with engine.begin() as connection:
            connection.exec_driver_sql('CREATE ROLE service_role BYPASSRLS')
            connection.exec_driver_sql('ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO service_role')
            connection.exec_driver_sql('ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO service_role')
        if existing:
            assert upgrade(engine, OLD_HEAD).returncode == 0
            with engine.connect() as connection:
                assert privileges(connection) == (True, True)
                assert sum(granted for _, granted in effective_table_grants(connection)) == 7
                before = coordination_state(connection)
        result = upgrade(engine, 'head')
        assert result.returncode == 0, result.stderr
        with engine.connect() as connection:
            assert privileges(connection) == (False, False)
            assert effective_table_grants(connection) == [(table, False) for table in sorted(COORDINATION_TABLES)]
            assert connection.exec_driver_sql('SELECT version_num FROM alembic_version').scalar_one() == HEAD
            owners, gist, slots = coordination_state(connection)
            assert owners == [(table, True, True, True) for table in sorted(COORDINATION_TABLES)]
            assert gist == [('ex_optimization_worker_exclusive_legacy', True, 'gist')]
            assert slots == [(1, None, False, None)]
            if existing:
                assert (owners, gist, slots) == before
            assert connection.exec_driver_sql("SELECT rolbypassrls FROM pg_roles WHERE rolname='service_role'").scalar_one()
            assert connection.exec_driver_sql("SELECT has_table_privilege('service_role', 'public.pedidos', 'SELECT')").scalar_one()


def privileges(connection):
    return tuple(connection.exec_driver_sql('''
        SELECT has_table_privilege('service_role', %s, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'),
               has_sequence_privilege('service_role', %s, 'SELECT,UPDATE,USAGE')
    ''', (INTERNAL_TABLE, EVENT_SEQUENCE)).one())


def effective_table_grants(connection):
    return connection.exec_driver_sql('''
        SELECT c.relname, has_table_privilege('service_role', c.oid,
                   'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = ANY(%s) ORDER BY c.relname
    ''', (list(COORDINATION_TABLES),)).all()


def coordination_state(connection):
    owners = connection.exec_driver_sql('''
        SELECT c.relname, c.relrowsecurity, pg_get_userbyid(c.relowner) = current_user,
               has_table_privilege(current_user, c.oid, 'SELECT') AND
               has_table_privilege(current_user, c.oid, 'INSERT') AND
               has_table_privilege(current_user, c.oid, 'UPDATE') AND
               has_table_privilege(current_user, c.oid, 'DELETE')
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = ANY(%s) ORDER BY c.relname
    ''', (list(COORDINATION_TABLES),)).all()
    gist = connection.exec_driver_sql('''
        SELECT c.conname, c.convalidated, am.amname
        FROM pg_constraint c JOIN pg_class i ON i.oid = c.conindid
        JOIN pg_am am ON am.oid = i.relam
        WHERE c.conrelid = 'public.optimization_worker_jobs'::regclass AND c.contype = 'x'
    ''').all()
    slots = connection.exec_driver_sql(
        'SELECT id, lab, draining, ready_at FROM optimization_worker_slots ORDER BY id'
    ).all()
    return owners, gist, slots


def test_unexpected_inherited_privileges_abort_upgrade(tmp_path):
    with temporary_postgres(tmp_path) as pg, new_database(pg) as engine:
        with engine.begin() as connection:
            connection.exec_driver_sql('CREATE ROLE service_role BYPASSRLS')
            connection.exec_driver_sql('CREATE ROLE coordination_extra')
            connection.exec_driver_sql('GRANT coordination_extra TO service_role')
        assert upgrade(engine, OLD_HEAD).returncode == 0
        with engine.begin() as connection:
            connection.exec_driver_sql('GRANT SELECT ON public.optimization_worker_jobs TO coordination_extra')
            connection.exec_driver_sql('GRANT SELECT ON SEQUENCE public.optimization_scaling_event_id_seq TO service_role')
        result = upgrade(engine, 'head')
        assert result.returncode != 0
        assert 'Unexpected effective service_role privilege' in result.stderr
        with engine.connect() as connection:
            assert privileges(connection) == (True, True)
            assert connection.exec_driver_sql('SELECT version_num FROM alembic_version').scalar_one() == OLD_HEAD
