from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CHAR,
    CheckConstraint,
    DDL,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    Index,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    BigInteger,
    Identity,
    event,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import ExcludeConstraint, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.shared.database import Base


class Rol(Base):
    __tablename__ = "roles"

    id_rol: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    descripcion: Mapped[str | None] = mapped_column(String(150))
    
class Permiso(Base):
    """Acción que un rol puede tener autorizada (S1-RBAC). El código es `modulo.accion`."""

    __tablename__ = "permisos"
    __table_args__ = (
        CheckConstraint("codigo ~ '^[a-z]+\\.[a-z]+$'", name="ck_permisos_codigo_formato"),
        CheckConstraint("codigo LIKE modulo || '.%'", name="ck_permisos_modulo_coincide"),
    )

    id_permiso: Mapped[int] = mapped_column(Integer, primary_key=True)
    codigo: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    modulo: Mapped[str] = mapped_column(String(30), nullable=False)
    descripcion: Mapped[str] = mapped_column(String(150), nullable=False)


class RolPermiso(Base):
    """Permiso asignado a un rol. Es la fuente de verdad de la autorización (S1-RBAC)."""

    __tablename__ = "rol_permisos"

    id_rol: Mapped[int] = mapped_column(
        ForeignKey("roles.id_rol", ondelete="CASCADE", name="fk_rol_permisos_rol"),
        primary_key=True,
    )
    id_permiso: Mapped[int] = mapped_column(
        ForeignKey("permisos.id_permiso", ondelete="CASCADE", name="fk_rol_permisos_permiso"),
        primary_key=True,
    )

class Usuario(Base):
    __tablename__ = "usuarios"
    __table_args__ = (
        UniqueConstraint("dni", name="usuarios_dni_key"),
        UniqueConstraint("usuario", name="usuarios_usuario_key"),
        CheckConstraint("dni ~ '^[0-9]{8}$'", name="ck_usuarios_dni_formato"),
        CheckConstraint("usuario ~ '^[A-Za-z][0-9]{8}$'", name="ck_usuarios_usuario_formato"),
    )

    id_usuario: Mapped[int] = mapped_column(Integer, primary_key=True)
    dni: Mapped[str] = mapped_column(CHAR(8), nullable=False)
    nombres: Mapped[str] = mapped_column(String(100), nullable=False)
    apellidos: Mapped[str] = mapped_column(String(100), nullable=False)
    usuario: Mapped[str] = mapped_column(String(9), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    estado: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    fecha_creacion: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # NG-22: se incrementa al cambiar contraseña, rol o estado, o al cerrar todas
    # las sesiones; un token emitido con otra versión deja de ser válido.
    sesion_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0", default=0)

    id_rol: Mapped[int] = mapped_column(
        ForeignKey("roles.id_rol"),
        nullable=False
    )
    movimientos_inventario: Mapped[list["MovimientoInventario"]] = relationship(
        back_populates="usuario",
        passive_deletes="all",
    )


class TipoVidrio(Base):
    __tablename__ = "tipos_vidrio"
    __table_args__ = (UniqueConstraint("nombre", name="tipos_vidrio_nombre_key"),)

    id_tipo_vidrio: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre: Mapped[str] = mapped_column(String(100), nullable=False)
    descripcion: Mapped[str | None] = mapped_column(Text)
    estado: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())


class TipoVidrioEspesor(Base):
    __tablename__ = "tipos_vidrio_espesores"
    __table_args__ = (
        PrimaryKeyConstraint("id_tipo_vidrio", "espesor_mm", name="pk_tipos_vidrio_espesores"),
        CheckConstraint("espesor_mm > 0", name="ck_tipos_vidrio_espesores_espesor_positivo"),
    )

    id_tipo_vidrio: Mapped[int] = mapped_column(
        ForeignKey("tipos_vidrio.id_tipo_vidrio", name="fk_tipos_vidrio_espesores_tipo_vidrio"),
        nullable=False,
    )
    espesor_mm: Mapped[Decimal] = mapped_column(Numeric(4, 1), nullable=False)


class Plancha(Base):
    __tablename__ = "planchas"
    __table_args__ = (
        CheckConstraint("ancho_mm > 0", name="ck_planchas_ancho_positivo"),
        CheckConstraint("alto_mm > 0", name="ck_planchas_alto_positivo"),
        ForeignKeyConstraint(
            ["id_tipo_vidrio", "espesor_mm"],
            ["tipos_vidrio_espesores.id_tipo_vidrio", "tipos_vidrio_espesores.espesor_mm"],
            name="fk_planchas_tipo_espesor",
        ),
        CheckConstraint("cantidad >= 0", name="ck_planchas_cantidad"),
        Index("ix_planchas_stock_compatible", "id_tipo_vidrio", "espesor_mm", "estado"),
    )

    id_plancha: Mapped[int] = mapped_column(Integer, primary_key=True)
    ancho_mm: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    alto_mm: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    espesor_mm: Mapped[Decimal] = mapped_column(Numeric(4, 1), nullable=False)
    cantidad: Mapped[int] = mapped_column(Integer, nullable=False)
    estado: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    fecha_registro: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    id_tipo_vidrio: Mapped[int] = mapped_column(
        ForeignKey("tipos_vidrio.id_tipo_vidrio"),
        nullable=False
    )
    movimientos_inventario: Mapped[list["MovimientoInventario"]] = relationship(
        back_populates="plancha",
        passive_deletes="all",
    )


class Retazo(Base):
    __tablename__ = "retazos"
    __table_args__ = (
        ForeignKeyConstraint(
            ["id_tipo_vidrio", "espesor_mm"],
            ["tipos_vidrio_espesores.id_tipo_vidrio", "tipos_vidrio_espesores.espesor_mm"],
            name="fk_retazos_tipo_espesor",
        ),
        CheckConstraint("area_mm2 > 0", name="ck_retazos_area_positiva"),
        Index("ix_retazos_stock_compatible", "id_tipo_vidrio", "espesor_mm", "estado"),
    )

    id_retazo: Mapped[int] = mapped_column(Integer, primary_key=True)
    codigo: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    espesor_mm: Mapped[Decimal] = mapped_column(Numeric(4, 1), nullable=False)
    geometria: Mapped[dict] = mapped_column(JSONB, nullable=False)
    area_mm2: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    estado: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    fecha_registro: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    id_ejecucion_origen: Mapped[int | None] = mapped_column(
        ForeignKey("ejecuciones_optimizacion.id_ejecucion"), nullable=True
    )

    id_tipo_vidrio: Mapped[int] = mapped_column(
        ForeignKey("tipos_vidrio.id_tipo_vidrio"),
        nullable=False
    )
    movimientos_inventario: Mapped[list["MovimientoInventario"]] = relationship(
        back_populates="retazo",
        passive_deletes="all",
    )

class Cliente(Base):
    __tablename__ = "clientes"
    __table_args__ = (
        UniqueConstraint(
            "tipo_documento",
            "numero_documento",
            name="uq_clientes_tipo_numero_documento",
        ),
    )

    id_cliente: Mapped[int] = mapped_column(Integer, primary_key=True)
    tipo_documento: Mapped[str | None] = mapped_column(String, nullable=True)
    numero_documento: Mapped[str | None] = mapped_column(String, nullable=True)
    nombre_razon_social: Mapped[str] = mapped_column(String, nullable=False)
    telefono: Mapped[str | None] = mapped_column(String, nullable=True)
    estado: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )
    fecha_registro: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

class Pedido(Base):
    __tablename__ = "pedidos"
    __table_args__ = (
        CheckConstraint(
            "estado IN ('PENDIENTE', 'EN_OPTIMIZACION', 'OPTIMIZADO', 'CONFIRMADO', 'CANCELADO')",
            name="ck_pedidos_estado",
        ),
        Index("ix_pedidos_estado_fecha", "estado", "fecha_registro"),
    )

    id_pedido: Mapped[int] = mapped_column(Integer, primary_key=True)
    fecha_registro: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    estado: Mapped[str] = mapped_column(String(20), default="PENDIENTE")

    id_usuario_registro: Mapped[int] = mapped_column(
        ForeignKey("usuarios.id_usuario"),
        nullable=False
    )

    id_cliente: Mapped[int | None] = mapped_column(
        ForeignKey("clientes.id_cliente", name="fk_pedidos_cliente"),
        nullable=True,
    )


    optimizacion_vinculos: Mapped[list["OptimizacionPedido"]] = relationship(back_populates="pedido", passive_deletes="all")

class Pieza(Base):
    __tablename__ = "piezas"
    __table_args__ = (
        ForeignKeyConstraint(
            ["id_tipo_vidrio", "espesor_mm"],
            ["tipos_vidrio_espesores.id_tipo_vidrio", "tipos_vidrio_espesores.espesor_mm"],
            name="fk_piezas_tipo_espesor",
        ),
        CheckConstraint(
            "tipo_forma IN ('RECTANGULO', 'CIRCUNFERENCIA', 'POLIGONO_CONVEXO')",
            name="ck_piezas_tipo_forma",
        ),
        CheckConstraint("cantidad > 0", name="ck_piezas_cantidad"),
        CheckConstraint("area_mm2 > 0", name="ck_piezas_area_positiva"),
    )

    id_tipo_vidrio: Mapped[int] = mapped_column(Integer, nullable=False)
    espesor_mm: Mapped[Decimal] = mapped_column(Numeric(4, 1), nullable=False)

    id_pieza: Mapped[int] = mapped_column(Integer, primary_key=True)
    tipo_forma: Mapped[str] = mapped_column(String(30), nullable=False)
    cantidad: Mapped[int] = mapped_column(Integer, nullable=False)
    dimensiones: Mapped[dict | None] = mapped_column(JSONB)
    geometria: Mapped[dict] = mapped_column(JSONB, nullable=False)
    area_mm2: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)

    id_pedido: Mapped[int] = mapped_column(
        ForeignKey("pedidos.id_pedido"),
        nullable=False
    )


class Configuracion(Base):
    __tablename__ = "configuraciones"
    __table_args__ = (
        UniqueConstraint("version", name="configuraciones_version_key"),
        CheckConstraint("version > 0", name="ck_configuraciones_version"),
        CheckConstraint("separacion_mm >= 0", name="ck_configuraciones_separacion"),
        CheckConstraint("margen_mm >= 0", name="ck_configuraciones_margen"),
        CheckConstraint("resolucion_raster_mm > 0", name="ck_configuraciones_resolucion"),
        CheckConstraint(
            "paso_angular_grados > 0 AND paso_angular_grados <= 360",
            name="ck_configuraciones_paso_angular",
        ),
        CheckConstraint("ancho_min_retazo_mm >= 0", name="ck_configuraciones_ancho_retazo"),
        CheckConstraint("alto_min_retazo_mm >= 0", name="ck_configuraciones_alto_retazo"),
    )

    id_configuracion: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    separacion_mm: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False)
    margen_mm: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False)
    resolucion_raster_mm: Mapped[Decimal] = mapped_column(Numeric(8, 3), nullable=False)
    paso_angular_grados: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    ancho_min_retazo_mm: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    alto_min_retazo_mm: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    vigente: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true())
    id_usuario_creacion: Mapped[int] = mapped_column(
        ForeignKey("usuarios.id_usuario"), nullable=False
    )
    fecha_creacion: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Optimizacion(Base):
    __tablename__ = "optimizaciones"
    __table_args__ = (
        CheckConstraint(
            "estado IN ('EN_EJECUCION', 'COMPLETADA', 'SIN_SOLUCION', 'FALLIDA')",
            name="ck_optimizaciones_estado",
        ),
        Index("ix_optimizaciones_pedido_fecha", "id_pedido", "fecha_inicio"),
        UniqueConstraint("id_usuario_ejecutor", "comparison_key", name="uq_optimizaciones_comparison_key"),
        UniqueConstraint("id_usuario_ejecutor", "ff_request_key", name="uq_optimizaciones_ff_request_key"),
        CheckConstraint("comparison_version > 0", name="ck_optimizaciones_comparison_version"),
        CheckConstraint("(comparison_key IS NULL) = (comparison_snapshot IS NULL)",
                        name="ck_optimizaciones_comparison_metadata"),
        CheckConstraint("ff_request_key IS NULL OR (comparison_key IS NULL AND criterio_seleccion_version = 'S1-FF-v1')",
                        name="ck_optimizaciones_ff_request"),
    )

    id_optimizacion: Mapped[int] = mapped_column(Integer, primary_key=True)
    fecha_inicio: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fecha_fin: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    estado: Mapped[str] = mapped_column(String(20), nullable=False)
    id_pedido: Mapped[int] = mapped_column(ForeignKey("pedidos.id_pedido"), nullable=False)
    id_configuracion: Mapped[int] = mapped_column(
        ForeignKey("configuraciones.id_configuracion"), nullable=False
    )
    id_usuario_ejecutor: Mapped[int] = mapped_column(ForeignKey("usuarios.id_usuario"), nullable=False)
    criterio_seleccion_version: Mapped[str] = mapped_column(String(20), nullable=False)
    comparison_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ff_request_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    comparison_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    comparison_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    id_ejecucion_seleccionada: Mapped[int | None] = mapped_column(
        ForeignKey(
            "ejecuciones_optimizacion.id_ejecucion",
            name="fk_optimizaciones_ejecucion_seleccionada",
            use_alter=True,
        ),
        nullable=True,
    )
    movimientos_inventario: Mapped[list["MovimientoInventario"]] = relationship(
        back_populates="optimizacion",
        passive_deletes="all",
    )


    pedido_vinculos: Mapped[list["OptimizacionPedido"]] = relationship(back_populates="optimizacion", passive_deletes="all")


class OptimizationWorkerPolicy(Base):
    __tablename__ = "optimization_worker_policy"
    __table_args__ = (CheckConstraint("id = 1", name="ck_optimization_worker_policy_singleton"),
                      CheckConstraint("NOT mixed OR pilot", name="ck_optimization_worker_policy_mixed"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    pilot: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    mixed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))


event.listen(OptimizationWorkerPolicy.__table__, "after_create",
             DDL("INSERT INTO %(fullname)s (id, pilot) VALUES (1, false)"))


class OptimizationScalingState(Base):
    __tablename__ = "optimization_scaling_state"
    __table_args__ = (CheckConstraint("id = 1", name="ck_optimization_scaling_state_singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    document: Mapped[dict] = mapped_column(JSONB, nullable=False)


class OptimizationScalingEvent(Base):
    __tablename__ = "optimization_scaling_event"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()"),
    )
    detail: Mapped[dict] = mapped_column(JSONB, nullable=False)


class OptimizationWorkerSlot(Base):
    __tablename__ = "optimization_worker_slots"
    __table_args__ = (CheckConstraint("(id = 1 AND lab IS NULL) OR (id BETWEEN 2 AND 32 AND lab IS NOT NULL AND jsonb_typeof(lab) = 'object')",
                                      name="ck_optimization_worker_slot_config"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    lab: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    draining: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


event.listen(OptimizationWorkerSlot.__table__, "after_create", DDL("INSERT INTO %(fullname)s (id) VALUES (1)"))


class OptimizationWorkerJob(Base):
    __tablename__ = "optimization_worker_jobs"
    __table_args__ = (
        CheckConstraint("state IN ('WAITING', 'RUNNING', 'RECOVERY_BLOCKED', 'TERMINAL')",
                        name="ck_optimization_worker_job_state"),
        CheckConstraint("((state IN ('RUNNING', 'RECOVERY_BLOCKED')) AND slot IS NOT NULL AND slot BETWEEN 1 AND 32 "
                        "AND (slot = 1 OR kind = 'V2') "
                        "AND owner_token IS NOT NULL AND heartbeat_at IS NOT NULL) OR "
                        "(state IN ('WAITING', 'TERMINAL') AND slot IS NULL)", name="ck_optimization_worker_job_slot"),
        CheckConstraint("(owner_token IS NULL) = (heartbeat_at IS NULL) AND "
                        "(state <> 'WAITING' OR owner_token IS NULL)", name="ck_optimization_worker_job_owner"),
        CheckConstraint("generation >= 0 AND (owner_token IS NULL OR generation > 0)",
                        name="ck_optimization_worker_job_generation"),
        CheckConstraint("kind IN ('FF', 'V1', 'V2') AND (kind <> 'V1' OR state <> 'WAITING')",
                        name="ck_optimization_worker_job_kind"),
        UniqueConstraint("slot", name="uq_optimization_worker_global_slot"),
        ExcludeConstraint((text("(CASE WHEN slot IS NULL THEN NULL ELSE int4range(slot, "
                           "CASE WHEN kind = 'V2' THEN slot + 1 ELSE NULL END) END)"), "&&"),
                          name="ex_optimization_worker_exclusive_legacy", using="gist"),
        Index("ix_optimization_worker_waiting", "comparison_id", postgresql_where=text("state = 'WAITING'")),
    )

    comparison_id: Mapped[int] = mapped_column(ForeignKey("optimizaciones.id_optimizacion"),
                                               primary_key=True, autoincrement=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    slot: Mapped[int | None] = mapped_column(ForeignKey("optimization_worker_slots.id", name="fk_optimization_worker_enabled_slot"))
    owner_token: Mapped[str | None] = mapped_column(String(32))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    generation: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    kind: Mapped[str] = mapped_column(String(2), nullable=False, server_default="V2")


class OptimizationWorkerAttempt(Base):
    __tablename__ = "optimization_worker_attempts"
    __table_args__ = (
        CheckConstraint("generation > 0", name="ck_optimization_worker_attempt_generation"),
        CheckConstraint("(closed_at IS NULL) = (closure IS NULL)", name="ck_optimization_worker_attempt_closure"),
        CheckConstraint("worker_identity IS NULL OR dispatch_at IS NOT NULL",
                        name="ck_optimization_worker_attempt_dispatch"),
        UniqueConstraint("owner_token", name="uq_optimization_worker_attempt_owner"),
    )

    comparison_id: Mapped[int] = mapped_column(ForeignKey("optimization_worker_jobs.comparison_id"),
                                               primary_key=True, autoincrement=False)
    generation: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    owner_token: Mapped[str] = mapped_column(String(32), nullable=False)
    owner_identity: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    owner_scope: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    dispatch_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    worker_identity: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closure: Mapped[str | None] = mapped_column(String(32))


class OptimizationProgressStream(Base):
    __tablename__ = "optimization_progress_streams"
    __table_args__ = (CheckConstraint("last_sequence > 0", name="ck_optimization_progress_sequence"),)

    job_id: Mapped[int] = mapped_column(ForeignKey("optimization_worker_jobs.comparison_id", ondelete="CASCADE"),
                                        primary_key=True, autoincrement=False)
    last_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    active_execution_id: Mapped[int | None] = mapped_column(ForeignKey("ejecuciones_optimizacion.id_ejecucion"))


class OptimizationProgressEvent(Base):
    __tablename__ = "optimization_progress_events"
    __table_args__ = (CheckConstraint("sequence > 0", name="ck_optimization_progress_event_sequence"),
        CheckConstraint("kind IN ('WAITING', 'RUNNING', 'RECOVERY_BLOCKED', 'TERMINAL', 'CANCELLATION_REQUESTED', "
                        "'ENGINE_STARTED', 'ENGINE_FINISHED')", name="ck_optimization_progress_event_kind"),
        CheckConstraint("(kind IN ('ENGINE_STARTED', 'ENGINE_FINISHED')) = (execution_id IS NOT NULL) AND "
                        "(kind = 'ENGINE_FINISHED') = (reason IS NOT NULL)", name="ck_optimization_progress_event_data"),
        Index("ix_optimization_progress_event_expiration", "occurred_at"))

    job_id: Mapped[int] = mapped_column(ForeignKey("optimization_progress_streams.job_id", ondelete="CASCADE"),
                                        primary_key=True, autoincrement=False)
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    execution_id: Mapped[int | None] = mapped_column(ForeignKey("ejecuciones_optimizacion.id_ejecucion"))
    reason: Mapped[str | None] = mapped_column(String(32))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class OptimizationStockProtection(Base):
    __tablename__ = "optimization_stock_protections"
    __table_args__ = (CheckConstraint("source IN ('PLANCHA', 'RETAZO') AND material_id > 0 AND units > 0 "
                                     "AND (source = 'PLANCHA' OR units = 1)", name="ck_optimization_stock_protection_shape"),
                      Index("ix_optimization_stock_protection_material", "source", "material_id"))

    job_id: Mapped[int] = mapped_column(ForeignKey("optimization_worker_jobs.comparison_id", ondelete="CASCADE"),
                                       primary_key=True, autoincrement=False)
    source: Mapped[str] = mapped_column(String(7), primary_key=True)
    material_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    units: Mapped[int] = mapped_column(Integer, nullable=False)


class OptimizacionPedido(Base):
    __tablename__ = "optimizacion_pedidos"
    __table_args__ = (
        PrimaryKeyConstraint("id_optimizacion", "id_pedido", name="pk_optimizacion_pedidos"),
        Index("ix_optimizacion_pedidos_pedido", "id_pedido", "id_optimizacion"),
    )
    id_optimizacion: Mapped[int] = mapped_column(ForeignKey("optimizaciones.id_optimizacion", name="fk_optimizacion_pedidos_optimizacion"), nullable=False)
    id_pedido: Mapped[int] = mapped_column(ForeignKey("pedidos.id_pedido", name="fk_optimizacion_pedidos_pedido"), nullable=False)
    optimizacion: Mapped["Optimizacion"] = relationship(back_populates="pedido_vinculos")
    pedido: Mapped["Pedido"] = relationship(back_populates="optimizacion_vinculos")


_EVENTOS_MOVIMIENTO_INVENTARIO = ("'BAJA_ROTURA', 'BAJA_MERMA', 'BAJA_ERROR_REGISTRO', 'BAJA_RETIRO', "
                                  "'CONSUMO_OPTIMIZACION', 'AJUSTE_CANTIDAD', 'AJUSTE_ESTADO'")
_EVENTOS_BAJA_MANUAL = (
    "'BAJA_ROTURA', 'BAJA_MERMA', 'BAJA_ERROR_REGISTRO', 'BAJA_RETIRO'"
)


class MovimientoInventario(Base):
    __tablename__ = "movimientos_inventario"
    __table_args__ = (
        CheckConstraint(
            "(id_plancha IS NOT NULL) <> (id_retazo IS NOT NULL)",
            name="ck_movimientos_inventario_recurso_xor",
        ),
        CheckConstraint(
            f"tipo_evento IN ({_EVENTOS_MOVIMIENTO_INVENTARIO})",
            name="ck_movimientos_inventario_tipo_evento",
        ),
        CheckConstraint(
            "length(trim(motivo)) > 0",
            name="ck_movimientos_inventario_motivo_no_vacio",
        ),
        CheckConstraint("cantidad_afectada IS NULL OR cantidad_afectada > 0",
                        name="ck_movimientos_cantidad_positiva"),
        CheckConstraint("id_retazo IS NULL OR cantidad_afectada IS NULL OR cantidad_afectada = 1",
                        name="ck_movimientos_retazo_unitario"),
        Index(
            "ix_movimientos_inventario_plancha_fecha",
            "id_plancha",
            "fecha",
            "id_movimiento",
        ),
        Index(
            "ix_movimientos_inventario_retazo_fecha",
            "id_retazo",
            "fecha",
            "id_movimiento",
        ),
        Index(
            "uq_movimientos_baja_manual_retazo",
            "id_retazo",
            unique=True,
            postgresql_where=text(f"tipo_evento IN ({_EVENTOS_BAJA_MANUAL})"),
            sqlite_where=text(f"tipo_evento IN ({_EVENTOS_BAJA_MANUAL})"),
        ),
    )

    id_movimiento: Mapped[int] = mapped_column(Integer, primary_key=True)
    id_plancha: Mapped[int | None] = mapped_column(
        ForeignKey("planchas.id_plancha", name="fk_movimientos_inventario_plancha"),
        nullable=True,
    )
    id_retazo: Mapped[int | None] = mapped_column(
        ForeignKey("retazos.id_retazo", name="fk_movimientos_inventario_retazo"),
        nullable=True,
    )
    cantidad_afectada: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tipo_evento: Mapped[str] = mapped_column(String(30), nullable=False)
    motivo: Mapped[str] = mapped_column(Text, nullable=False)
    observacion: Mapped[str | None] = mapped_column(Text, nullable=True)
    id_usuario: Mapped[int] = mapped_column(
        ForeignKey("usuarios.id_usuario", name="fk_movimientos_inventario_usuario"),
        nullable=False,
    )
    fecha: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    id_optimizacion: Mapped[int | None] = mapped_column(
        ForeignKey("optimizaciones.id_optimizacion", name="fk_movimientos_inventario_optimizacion"),
        nullable=True,
    )

    plancha: Mapped[Plancha | None] = relationship(back_populates="movimientos_inventario")
    retazo: Mapped[Retazo | None] = relationship(back_populates="movimientos_inventario")
    usuario: Mapped[Usuario] = relationship(back_populates="movimientos_inventario")
    optimizacion: Mapped[Optimizacion | None] = relationship(back_populates="movimientos_inventario")


class EjecucionOptimizacion(Base):
    __tablename__ = "ejecuciones_optimizacion"
    __table_args__ = (
        CheckConstraint("metodo IN ('FF', 'BF', 'WF', 'HF', 'M5', 'M6-BS')", name="ck_ejecuciones_metodo"),
        CheckConstraint(
            "estado IN ('EN_EJECUCION', 'COMPLETADA', 'FALLIDA')",
            name="ck_ejecuciones_estado",
        ),
        UniqueConstraint("id_optimizacion", "metodo", name="ejecuciones_optimizacion_metodo_key"),
    )

    id_ejecucion: Mapped[int] = mapped_column(Integer, primary_key=True)
    id_optimizacion: Mapped[int] = mapped_column(
        ForeignKey(
            "optimizaciones.id_optimizacion",
            name="ejecuciones_optimizacion_id_optimizacion_fkey",
        ), nullable=False
    )
    metodo: Mapped[str] = mapped_column(String(10), nullable=False)
    fecha_inicio: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fecha_fin: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    estado: Mapped[str] = mapped_column(String(20), nullable=False)
    completo: Mapped[bool] = mapped_column(Boolean, nullable=False)
    patron_resultado: Mapped[dict | None] = mapped_column(JSONB)


class MaterialUtilizado(Base):
    __tablename__ = "materiales_utilizados"
    __table_args__ = (
        CheckConstraint("cantidad_utilizada > 0", name="ck_materiales_cantidad"),
        CheckConstraint(
            "(id_plancha IS NOT NULL) <> (id_retazo IS NOT NULL)",
            name="ck_materiales_fuente",
        ),
        Index("ix_materiales_ejecucion", "id_ejecucion"),
    )

    id_material_utilizado: Mapped[int] = mapped_column(Integer, primary_key=True)
    id_ejecucion: Mapped[int] = mapped_column(
        ForeignKey("ejecuciones_optimizacion.id_ejecucion"), nullable=False
    )
    id_plancha: Mapped[int | None] = mapped_column(ForeignKey("planchas.id_plancha"), nullable=True)
    id_retazo: Mapped[int | None] = mapped_column(ForeignKey("retazos.id_retazo"), nullable=True)
    cantidad_utilizada: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")


class MetricaEjecucion(Base):
    __tablename__ = "metricas_ejecucion"
    __table_args__ = (
        CheckConstraint(
            "area_material_total_mm2 > 0",
            name="ck_metricas_area_material_total",
        ),
        CheckConstraint(
            "area_piezas_colocadas_mm2 >= 0",
            name="ck_metricas_area_piezas_colocadas",
        ),
        CheckConstraint(
            "aprovechamiento_pct >= 0 AND aprovechamiento_pct <= 100",
            name="ck_metricas_aprovechamiento",
        ),
        CheckConstraint(
            "merma_mm2 >= 0",
            name="ck_metricas_merma",
        ),
        CheckConstraint(
            "retazo_recuperable_mm2 >= 0",
            name="ck_metricas_retazo_recuperable",
        ),
        CheckConstraint(
            "planchas_nuevas_usadas >= 0",
            name="ck_metricas_planchas_nuevas",
        ),
        CheckConstraint(
            "tiempo_computacional_ms >= 0",
            name="ck_metricas_tiempo_computacional",
        ),
        CheckConstraint(
            "memoria_pico_mb >= 0",
            name="ck_metricas_memoria_pico",
        ),
        CheckConstraint(
            "tiempo_cpu_ms >= 0",
            name="ck_metricas_tiempo_cpu",
        ),
    )

    id_metrica: Mapped[int] = mapped_column(Integer, primary_key=True)

    id_ejecucion: Mapped[int] = mapped_column(
        ForeignKey("ejecuciones_optimizacion.id_ejecucion"),
        unique=True,
        nullable=False,
    )

    area_material_total_mm2: Mapped[Decimal] = mapped_column(
        Numeric(18, 2),
        nullable=False,
    )

    area_piezas_colocadas_mm2: Mapped[Decimal] = mapped_column(
        Numeric(18, 2),
        nullable=False,
    )

    aprovechamiento_pct: Mapped[Decimal] = mapped_column(
        Numeric(6, 3),
        nullable=False,
    )

    merma_mm2: Mapped[Decimal] = mapped_column(
        Numeric(18, 2),
        nullable=False,
    )

    retazo_recuperable_mm2: Mapped[Decimal] = mapped_column(
        Numeric(18, 2),
        nullable=False,
    )

    planchas_nuevas_usadas: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    tiempo_computacional_ms: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )

    memoria_pico_mb: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 3),
        nullable=True,
    )

    tiempo_cpu_ms: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
    )


class IntentoLogin(Base):
    """Intentos fallidos de inicio de sesión por cuenta o por IP (EN-SEC-001).

    Una fila por clave. Se guarda en PostgreSQL y no en memoria para que el
    límite sea el mismo en todos los procesos web y workers.
    """

    __tablename__ = "intentos_login"
    __table_args__ = (
        PrimaryKeyConstraint("alcance", "clave", name="pk_intentos_login"),
        CheckConstraint("alcance IN ('account', 'ip')", name="ck_intentos_login_alcance"),
        CheckConstraint("fallos >= 0", name="ck_intentos_login_fallos"),
        Index("ix_intentos_login_actualizado_en", "actualizado_en"),
    )

    # account = usuario normalizado; ip = IP del cliente que entrega Uvicorn.
    alcance: Mapped[str] = mapped_column(String(10), nullable=False)
    clave: Mapped[str] = mapped_column(String(64), nullable=False)
    fallos: Mapped[int] = mapped_column(Integer, nullable=False)
    inicio_ventana: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    bloqueado_hasta: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    actualizado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AuditoriaOperacion(Base):
    """NG-06/NG-11: traza de las intervenciones sobre trabajos de optimización.

    Cada liberación manual (operador o Administrador) o automática de un trabajo
    bloqueado, y cada devolución de pedidos ajenos a PENDIENTE, deja una fila con
    quién, cuándo, por qué y el estado previo. No se borra ni se edita.
    """

    __tablename__ = "auditoria_operaciones"
    __table_args__ = (
        CheckConstraint(
            "accion IN ('LIBERAR_BLOQUEADO', 'LIBERACION_AUTOMATICA', 'LIBERAR_PEDIDOS')",
            name="ck_auditoria_operaciones_accion",
        ),
        CheckConstraint("length(trim(motivo)) >= 5", name="ck_auditoria_operaciones_motivo"),
        Index("ix_auditoria_operaciones_optimizacion", "id_optimizacion", "fecha"),
        Index("ix_auditoria_operaciones_usuario", "id_usuario"),
    )

    id_auditoria: Mapped[int] = mapped_column(Integer, primary_key=True)
    id_optimizacion: Mapped[int] = mapped_column(
        ForeignKey("optimizaciones.id_optimizacion", name="fk_auditoria_operaciones_optimizacion"), nullable=False)
    accion: Mapped[str] = mapped_column(String(30), nullable=False)
    motivo: Mapped[str] = mapped_column(Text, nullable=False)
    operador: Mapped[str] = mapped_column(String(100), nullable=False)
    id_usuario: Mapped[int | None] = mapped_column(
        ForeignKey("usuarios.id_usuario", name="fk_auditoria_operaciones_usuario"), nullable=True)
    estado_anterior: Mapped[str] = mapped_column(String(30), nullable=False)
    detalle: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'"))
    fecha: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class EventoSistema(Base):
    """Bandeja de eventos para GET /api/events (SSE). La llenan disparadores de PostgreSQL."""
    __tablename__ = "eventos_sistema"
    __table_args__ = (
        CheckConstraint("canal IN ('pedido', 'comparacion', 'inventario')", name="ck_eventos_sistema_canal"),
        Index("ix_eventos_sistema_fecha", "fecha"),
    )

    id_evento: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), Identity(always=False),
                                           primary_key=True)
    canal: Mapped[str] = mapped_column(String(20), nullable=False)
    datos: Mapped[dict] = mapped_column(JSONB, nullable=False)
    fecha: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


# NG-20: índices sobre claves foráneas (16 sin índice en la base real) y sobre
# los filtros del camino caliente del worker. Se declaran aquí para no reordenar
# los __table_args__ históricos; Alembic los compara igual.
FOREIGN_KEY_INDEXES = (
    Index("ix_rol_permisos_permiso", RolPermiso.id_permiso),
    Index("ix_usuarios_rol", Usuario.id_rol),
    Index("ix_configuraciones_usuario_creacion", Configuracion.id_usuario_creacion),
    Index("ix_pedidos_usuario_registro", Pedido.id_usuario_registro),
    Index("ix_pedidos_cliente", Pedido.id_cliente),
    Index("ix_optimizaciones_ejecucion_seleccionada", Optimizacion.id_ejecucion_seleccionada),
    Index("ix_optimizaciones_configuracion", Optimizacion.id_configuracion),
    Index("ix_piezas_pedido", Pieza.id_pedido),
    Index("ix_piezas_tipo_espesor", Pieza.id_tipo_vidrio, Pieza.espesor_mm),
    Index("ix_optimization_progress_streams_execution", OptimizationProgressStream.active_execution_id),
    Index("ix_retazos_ejecucion_origen", Retazo.id_ejecucion_origen),
    Index("ix_materiales_utilizados_plancha", MaterialUtilizado.id_plancha),
    Index("ix_materiales_utilizados_retazo", MaterialUtilizado.id_retazo),
    Index("ix_movimientos_inventario_optimizacion", MovimientoInventario.id_optimizacion),
    Index("ix_movimientos_inventario_usuario", MovimientoInventario.id_usuario),
    Index("ix_optimization_progress_events_execution", OptimizationProgressEvent.execution_id),
)
HOT_PATH_INDEXES = (
    # untracked_open() y require_legacy_admission() en cada reclamo del worker.
    Index("ix_optimizaciones_en_ejecucion", Optimizacion.id_optimizacion,
          postgresql_where=text("estado = 'EN_EJECUCION'")),
    # block_stale() y blocked(): trabajos con plaza, consultados en cada ciclo.
    Index("ix_optimization_worker_active", OptimizationWorkerJob.state, OptimizationWorkerJob.heartbeat_at,
          postgresql_where=text("state IN ('RUNNING', 'RECOVERY_BLOCKED')")),
)
