import pytest

from .postgres_support import new_database, temporary_postgres, upgrade


OLD_HEAD = 's2conc01a500'
HEAD = 's2sec02a001'
INTERNAL_TABLE = 'public.optimization_worker_jobs'
EVENT_SEQUENCE = 'public.optimization_scaling_event_id_seq'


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
        result = upgrade(engine, 'head')
        assert result.returncode == 0, result.stderr
        with engine.connect() as connection:
            assert privileges(connection) == (False, False)
            assert connection.exec_driver_sql('SELECT version_num FROM alembic_version').scalar_one() == HEAD
            assert connection.exec_driver_sql('SELECT id FROM optimization_worker_slots').scalars().all() == [1]
            assert connection.exec_driver_sql("SELECT rolbypassrls FROM pg_roles WHERE rolname='service_role'").scalar_one()
            assert connection.exec_driver_sql("SELECT has_table_privilege('service_role', 'public.pedidos', 'SELECT')").scalar_one()


def privileges(connection):
    return tuple(connection.exec_driver_sql('''
        SELECT has_table_privilege('service_role', %s, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'),
               has_sequence_privilege('service_role', %s, 'SELECT,UPDATE,USAGE')
    ''', (INTERNAL_TABLE, EVENT_SEQUENCE)).one())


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
