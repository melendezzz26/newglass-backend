"""Operación segura y endurecimiento de la base (auditoría NG-06, NG-09, NG-11, NG-20, NG-22, NG-23, NG-59).

- auditoria_operaciones: traza de cada liberación de trabajos bloqueados o de
  pedidos ajenos (quién, cuándo, motivo y estado previo).
- usuarios.sesion_version: invalida tokens tras cambiar contraseña, rol o estado.
- movimientos_inventario: nuevos eventos AJUSTE_CANTIDAD y AJUSTE_ESTADO para que
  editar una plancha o un retazo deje rastro en el historial.
- Permisos optimization.supervise y users.admins, solo para el Administrador.
- 16 índices sobre claves foráneas y 2 índices parciales del camino del worker.
- eventos_sistema + disparadores: cada alta o cambio de pedido, cambio de
  estado de una optimización o cambio de inventario deja un evento y un
  pg_notify('newglass_eventos'). Alimenta GET /api/events (Server-Sent
  Events), que sustituye el sondeo de pedidos cada 15 s. Los disparadores
  cubren todas las rutas de escritura, incluido el worker.
- clientes: CHECK (NOT VALID) de DNI de 8 dígitos, RUC de 11 y teléfono de 9.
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


EVENT_FUNCTIONS = r"""
CREATE OR REPLACE FUNCTION newglass_registrar_evento(p_canal text, p_datos jsonb) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE nuevo bigint;
BEGIN
    INSERT INTO eventos_sistema (canal, datos) VALUES (p_canal, p_datos) RETURNING id_evento INTO nuevo;
    -- Se entrega al confirmar la transacción; si se revierte, nadie lo recibe.
    PERFORM pg_notify('newglass_eventos', json_build_object('id', nuevo, 'canal', p_canal, 'datos', p_datos)::text);
END $$;

CREATE OR REPLACE FUNCTION newglass_evento_pedido() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE accion text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        accion := 'creado';
    ELSIF NEW.estado IS DISTINCT FROM OLD.estado THEN
        accion := CASE WHEN NEW.estado = 'CANCELADO' THEN 'cancelado' ELSE 'estado' END;
    ELSE
        accion := 'actualizado';
    END IF;
    PERFORM newglass_registrar_evento('pedido', jsonb_build_object(
        'id_pedido', NEW.id_pedido, 'estado', NEW.estado, 'accion', accion));
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION newglass_evento_optimizacion() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM newglass_registrar_evento('comparacion', jsonb_build_object(
        'id', NEW.id_optimizacion, 'estado', NEW.estado, 'id_usuario', NEW.id_usuario_ejecutor));
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION newglass_evento_inventario() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM newglass_registrar_evento('inventario', jsonb_build_object(
        'tipo', CASE WHEN TG_TABLE_NAME = 'planchas' THEN 'plancha' ELSE 'retazo' END,
        'id', CASE WHEN TG_TABLE_NAME = 'planchas' THEN (to_jsonb(NEW) ->> 'id_plancha')::int
                   ELSE (to_jsonb(NEW) ->> 'id_retazo')::int END,
        'accion', CASE WHEN TG_OP = 'INSERT' THEN 'creado' ELSE 'actualizado' END));
    RETURN NULL;
END $$;
"""
EVENT_TRIGGER_NAMES = (
    ("pedidos", "tg_pedidos_evento"),
    ("optimizaciones", "tg_optimizaciones_evento"),
    ("planchas", "tg_planchas_evento"),
    ("retazos", "tg_retazos_evento"),
)
EVENT_TRIGGERS = (
    "CREATE TRIGGER tg_pedidos_evento AFTER INSERT OR UPDATE ON pedidos "
    "FOR EACH ROW EXECUTE FUNCTION newglass_evento_pedido()",
    "CREATE TRIGGER tg_optimizaciones_evento AFTER INSERT OR UPDATE OF estado ON optimizaciones "
    "FOR EACH ROW EXECUTE FUNCTION newglass_evento_optimizacion()",
    "CREATE TRIGGER tg_planchas_evento AFTER INSERT OR UPDATE ON planchas "
    "FOR EACH ROW EXECUTE FUNCTION newglass_evento_inventario()",
    "CREATE TRIGGER tg_retazos_evento AFTER INSERT OR UPDATE ON retazos "
    "FOR EACH ROW EXECUTE FUNCTION newglass_evento_inventario()",
)


CLIENT_CHECKS = (
    ("ck_clientes_documento",
     "(tipo_documento IS NULL AND numero_documento IS NULL) OR "
     "(tipo_documento = 'DNI' AND numero_documento ~ '^[0-9]{8}$') OR "
     "(tipo_documento = 'RUC' AND numero_documento ~ '^[0-9]{11}$')"),
    ("ck_clientes_telefono", "telefono IS NULL OR telefono ~ '^[0-9]{9}$'"),
    ("ck_clientes_nombre", "length(btrim(nombre_razon_social)) BETWEEN 1 AND 150"),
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

    # Profesor (02/12): DNI/RUC y teléfono solo con dígitos también en la base.
    # NOT VALID: se exige a filas nuevas o editadas sin bloquear por datos de
    # prueba antiguos; scripts/ o el hilo de limpieza pueden validarlas luego.
    for name, condition in CLIENT_CHECKS:
        op.execute(f"ALTER TABLE clientes ADD CONSTRAINT {name} CHECK ({condition}) NOT VALID")

    # Profesor (02/12) y NG-18: notificaciones del servidor en vez de sondeo.
    op.create_table(
        "eventos_sistema",
        sa.Column("id_evento", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("canal", sa.String(20), nullable=False),
        sa.Column("datos", postgresql.JSONB(), nullable=False),
        sa.Column("fecha", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("canal IN ('pedido', 'comparacion', 'inventario')", name="ck_eventos_sistema_canal"),
    )
    op.create_index("ix_eventos_sistema_fecha", "eventos_sistema", ["fecha"])
    op.execute(EVENT_FUNCTIONS)
    for statement in EVENT_TRIGGERS:
        op.execute(statement)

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
    for name, _ in CLIENT_CHECKS:
        op.execute(f"ALTER TABLE clientes DROP CONSTRAINT IF EXISTS {name}")
    for table, trigger in EVENT_TRIGGER_NAMES:
        op.execute(f"DROP TRIGGER IF EXISTS {trigger} ON {table}")
    op.execute("DROP FUNCTION IF EXISTS newglass_evento_pedido(), newglass_evento_optimizacion(), "
               "newglass_evento_inventario(), newglass_registrar_evento(text, jsonb)")
    op.drop_index("ix_eventos_sistema_fecha", table_name="eventos_sistema")
    op.drop_table("eventos_sistema")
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
