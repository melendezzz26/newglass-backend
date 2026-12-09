"""Operación segura y endurecimiento de la base (auditoría NG-06, NG-09, NG-11, NG-20, NG-22, NG-23, NG-59).

- auditoria_operaciones: traza de cada liberación de trabajos bloqueados o de
  pedidos ajenos (quién, cuándo, motivo y estado previo).
- usuarios.sesion_version: invalida tokens tras cambiar contraseña, rol o estado.
- movimientos_inventario: nuevos eventos AJUSTE_CANTIDAD y AJUSTE_ESTADO para que
  editar una plancha o un retazo deje rastro en el historial.
- Permisos optimization.supervise y users.admins, solo para el Administrador.
- 16 índices sobre claves foráneas y 2 índices parciales del camino del worker.
- RLS activado en todas las tablas de public y sin privilegios para anon y
  authenticated (defensa en profundidad en Supabase; el backend es dueño de las
  tablas y no se ve afectado).

Las tablas son pequeñas (17 MB en total en la base real): los índices se crean
dentro de la transacción con un lock_timeout corto en vez de CONCURRENTLY.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "s3ops01a001"
down_revision = "s2sec02a001"
branch_labels = depends_on = None

OLD_EVENTS = "'BAJA_ROTURA', 'BAJA_MERMA', 'BAJA_ERROR_REGISTRO', 'BAJA_RETIRO', 'CONSUMO_OPTIMIZACION'"
NEW_EVENTS = OLD_EVENTS + ", 'AJUSTE_CANTIDAD', 'AJUSTE_ESTADO'"

FOREIGN_KEY_INDEXES = (
    ("ix_rol_permisos_permiso", "rol_permisos", ["id_permiso"]),
    ("ix_usuarios_rol", "usuarios", ["id_rol"]),
    ("ix_configuraciones_usuario_creacion", "configuraciones", ["id_usuario_creacion"]),
    ("ix_pedidos_usuario_registro", "pedidos", ["id_usuario_registro"]),
    ("ix_pedidos_cliente", "pedidos", ["id_cliente"]),
    ("ix_optimizaciones_ejecucion_seleccionada", "optimizaciones", ["id_ejecucion_seleccionada"]),
    ("ix_optimizaciones_configuracion", "optimizaciones", ["id_configuracion"]),
    ("ix_piezas_pedido", "piezas", ["id_pedido"]),
    ("ix_piezas_tipo_espesor", "piezas", ["id_tipo_vidrio", "espesor_mm"]),
    ("ix_optimization_progress_streams_execution", "optimization_progress_streams", ["active_execution_id"]),
    ("ix_retazos_ejecucion_origen", "retazos", ["id_ejecucion_origen"]),
    ("ix_materiales_utilizados_plancha", "materiales_utilizados", ["id_plancha"]),
    ("ix_materiales_utilizados_retazo", "materiales_utilizados", ["id_retazo"]),
    ("ix_movimientos_inventario_optimizacion", "movimientos_inventario", ["id_optimizacion"]),
    ("ix_movimientos_inventario_usuario", "movimientos_inventario", ["id_usuario"]),
    ("ix_optimization_progress_events_execution", "optimization_progress_events", ["execution_id"]),
)

PERMISSIONS = (
    ("optimization.supervise", "optimization",
     "Supervisar y liberar trabajos de optimización de otros usuarios, con motivo"),
    ("users.admins", "users", "Crear cuentas de Administrador o asignar ese rol"),
)


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("usuarios", sa.Column("sesion_version", sa.Integer(), nullable=False, server_default="0"))

    op.drop_constraint("ck_movimientos_inventario_tipo_evento", "movimientos_inventario", type_="check")
    op.create_check_constraint("ck_movimientos_inventario_tipo_evento", "movimientos_inventario",
                               f"tipo_evento IN ({NEW_EVENTS})")

    op.create_table(
        "auditoria_operaciones",
        sa.Column("id_auditoria", sa.Integer(), primary_key=True),
        sa.Column("id_optimizacion", sa.Integer(), nullable=False),
        sa.Column("accion", sa.String(30), nullable=False),
        sa.Column("motivo", sa.Text(), nullable=False),
        sa.Column("operador", sa.String(100), nullable=False),
        sa.Column("id_usuario", sa.Integer(), nullable=True),
        sa.Column("estado_anterior", sa.String(30), nullable=False),
        sa.Column("detalle", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("fecha", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["id_optimizacion"], ["optimizaciones.id_optimizacion"],
                                name="fk_auditoria_operaciones_optimizacion"),
        sa.ForeignKeyConstraint(["id_usuario"], ["usuarios.id_usuario"], name="fk_auditoria_operaciones_usuario"),
        sa.CheckConstraint("accion IN ('LIBERAR_BLOQUEADO', 'LIBERACION_AUTOMATICA', 'LIBERAR_PEDIDOS')",
                           name="ck_auditoria_operaciones_accion"),
        sa.CheckConstraint("length(trim(motivo)) >= 5", name="ck_auditoria_operaciones_motivo"),
    )
    op.create_index("ix_auditoria_operaciones_optimizacion", "auditoria_operaciones", ["id_optimizacion", "fecha"])
    op.create_index("ix_auditoria_operaciones_usuario", "auditoria_operaciones", ["id_usuario"])

    for name, table, columns in FOREIGN_KEY_INDEXES:
        op.create_index(name, table, columns)
    op.create_index("ix_optimizaciones_en_ejecucion", "optimizaciones", ["id_optimizacion"],
                    postgresql_where=sa.text("estado = 'EN_EJECUCION'"))
    op.create_index("ix_optimization_worker_active", "optimization_worker_jobs", ["state", "heartbeat_at"],
                    postgresql_where=sa.text("state IN ('RUNNING', 'RECOVERY_BLOCKED')"))

    for code, module, description in PERMISSIONS:
        op.execute(sa.text(
            "INSERT INTO permisos (codigo, modulo, descripcion) SELECT :code, :module, :description "
            "WHERE NOT EXISTS (SELECT 1 FROM permisos WHERE codigo = :code)"
        ).bindparams(code=code, module=module, description=description))
        op.execute(sa.text(
            "INSERT INTO rol_permisos (id_rol, id_permiso) SELECT r.id_rol, p.id_permiso "
            "FROM roles r JOIN permisos p ON p.codigo = :code WHERE r.nombre = 'Administrador' "
            "AND NOT EXISTS (SELECT 1 FROM rol_permisos rp WHERE rp.id_rol = r.id_rol "
            "AND rp.id_permiso = p.id_permiso)"
        ).bindparams(code=code))

    # NG-09: RLS sin políticas en todo public. El dueño de las tablas (el
    # backend) no queda sujeto a RLS; anon y authenticated pierden todo acceso.
    op.execute("""DO $$ DECLARE item record; BEGIN
        FOR item IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relname <> 'alembic_version' LOOP
            EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', item.relname);
        END LOOP;
        IF to_regrole('anon') IS NOT NULL AND to_regrole('authenticated') IS NOT NULL THEN
            REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
            REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM anon, authenticated;
            ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM anon, authenticated;
            ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM anon, authenticated;
        END IF;
    END $$""")


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    # RLS and revoked anon/authenticated privileges are kept: restoring public
    # access would weaken security without making the older revision work better.
    for code, _, _ in PERMISSIONS:
        op.execute(sa.text("DELETE FROM rol_permisos WHERE id_permiso IN "
                           "(SELECT id_permiso FROM permisos WHERE codigo = :code)").bindparams(code=code))
        op.execute(sa.text("DELETE FROM permisos WHERE codigo = :code").bindparams(code=code))
    op.drop_index("ix_optimization_worker_active", table_name="optimization_worker_jobs")
    op.drop_index("ix_optimizaciones_en_ejecucion", table_name="optimizaciones")
    for name, table, _ in reversed(FOREIGN_KEY_INDEXES):
        op.drop_index(name, table_name=table)
    op.drop_index("ix_auditoria_operaciones_usuario", table_name="auditoria_operaciones")
    op.drop_index("ix_auditoria_operaciones_optimizacion", table_name="auditoria_operaciones")
    op.drop_table("auditoria_operaciones")
    op.execute("DELETE FROM movimientos_inventario WHERE tipo_evento IN ('AJUSTE_CANTIDAD', 'AJUSTE_ESTADO')")
    op.drop_constraint("ck_movimientos_inventario_tipo_evento", "movimientos_inventario", type_="check")
    op.create_check_constraint("ck_movimientos_inventario_tipo_evento", "movimientos_inventario",
                               f"tipo_evento IN ({OLD_EVENTS})")
    op.drop_column("usuarios", "sesion_version")
