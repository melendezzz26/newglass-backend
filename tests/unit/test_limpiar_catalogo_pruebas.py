"""Limpieza de tipos de vidrio de prueba: desactiva, no borra, y se puede revertir."""
from datetime import datetime, timezone
from decimal import Decimal
import io
import json

import pytest
from sqlalchemy import CheckConstraint, JSON, MetaData, create_engine, func, select
from sqlalchemy.dialects.postgresql import ExcludeConstraint, JSONB
from sqlalchemy.orm import sessionmaker

from app.models import Base, Cliente, Pedido, Pieza, Plancha, Retazo, Rol, TipoVidrio, TipoVidrioEspesor, Usuario
from scripts.limpiar_catalogo_pruebas import CATALOGO_SP005, clasificar, limpiar, main, verificar_catalogo

NOW = datetime(2026, 12, 9, tzinfo=timezone.utc)


@pytest.fixture
def factory():
    engine = create_engine("sqlite://")
    metadata = MetaData()
    for table in Base.metadata.tables.values():
        cloned = table.to_metadata(metadata)
        for constraint in list(cloned.constraints):
            if isinstance(constraint, (CheckConstraint, ExcludeConstraint)):
                cloned.constraints.discard(constraint)
        for column in cloned.columns:
            if isinstance(column.type, JSONB):
                column.type = JSON()
    metadata.create_all(engine)
    make = sessionmaker(bind=engine, expire_on_commit=False)
    with make() as s:
        s.add(Rol(id_rol=1, nombre="Operario"))
        s.add(Usuario(id_usuario=1, id_rol=1, dni="70000001", usuario="O70000001", nombres="Prueba",
                      apellidos="Catálogo", password_hash="x", estado=True, fecha_creacion=NOW))
        s.add(Cliente(id_cliente=1, nombre_razon_social="Cliente", estado=True, fecha_registro=NOW))
        tid = 0
        for tid, (nombre, espesores) in enumerate(CATALOGO_SP005.items(), start=1):
            s.add(TipoVidrio(id_tipo_vidrio=tid, nombre=nombre, estado=True))
            s.add_all(TipoVidrioEspesor(id_tipo_vidrio=tid, espesor_mm=e) for e in espesores)
        extra = {7: "QA corte 1126060626-adaptive", 8: "QA almacén 1126060626-adaptive",
                 9: "F2B-SYN-0e7e33a369-G1-5", 10: "F2B-SYN-3c974a2704-A-5", 11: "Templado"}
        for tid, nombre in extra.items():
            s.add(TipoVidrio(id_tipo_vidrio=tid, nombre=nombre, estado=tid != 10))
            s.add(TipoVidrioEspesor(id_tipo_vidrio=tid, espesor_mm=Decimal(5)))
        s.flush()
        for pid, tid in ((1, 1), (2, 7), (3, 8), (4, 9), (5, 10), (6, 11)):
            s.add(Plancha(id_plancha=pid, ancho_mm=1000, alto_mm=800, espesor_mm=CATALOGO_SP005["Incoloro"][0]
                          if tid == 1 else 5, cantidad=1, estado=True, fecha_registro=NOW, id_tipo_vidrio=tid))
        s.add(Retazo(id_retazo=1, codigo="R-1", espesor_mm=5, geometria={"type": "RECTANGULO"},
                     area_mm2=100, estado=True, fecha_registro=NOW, id_tipo_vidrio=9))
        s.add(Pedido(id_pedido=1, fecha_registro=NOW, estado="PENDIENTE", id_usuario_registro=1, id_cliente=1))
        s.add(Pieza(id_pieza=1, tipo_forma="RECTANGULO", cantidad=1, dimensiones={}, geometria={},
                    area_mm2=1, id_pedido=1, id_tipo_vidrio=7, espesor_mm=5))
        s.commit()
    yield make
    engine.dispose()


def estados(make, modelo):
    with make() as s:
        return dict(s.execute(select(modelo.__mapper__.primary_key[0], modelo.estado)).all())


def test_clasifica_los_nombres_observados_en_staging():
    assert clasificar("Incoloro") == "catalogo"
    assert clasificar("QA corte 1126054708-fixed") == "qa-autoscaling"
    assert clasificar("QA almacén 1126060626-adaptive") == "qa-autoscaling"
    assert clasificar("F2B-SYN-96a61548b2-F1-5") == "fase-2b-sintetico"
    assert clasificar("QA exclusivo almacén") == "qa-generico"
    assert clasificar("Templado") == "otro"


def test_catalogo_sp005_tiene_seis_tipos_y_28_combinaciones():
    assert len(CATALOGO_SP005) == 6
    assert sum(len(v) for v in CATALOGO_SP005.values()) == 28


def test_dry_run_no_escribe(factory):
    antes = estados(factory, TipoVidrio), estados(factory, Plancha), estados(factory, Retazo)
    out = io.StringIO()
    assert main([], session_factory=factory, out=out) == 0
    assert (estados(factory, TipoVidrio), estados(factory, Plancha), estados(factory, Retazo)) == antes
    assert "DRY-RUN" in out.getvalue() and "Catálogo SP-005 completo" in out.getvalue()


def test_aplicar_desactiva_solo_tipos_de_prueba_y_su_stock_sin_borrar(factory, tmp_path):
    informe = tmp_path / "limpieza.json"
    main(["--aplicar", "--informe", str(informe)], session_factory=factory, out=io.StringIO())
    tipos = estados(factory, TipoVidrio)
    assert all(tipos[i] for i in range(1, 7))          # catálogo intacto
    assert not any(tipos[i] for i in (7, 8, 9, 10))     # pruebas inactivas
    assert tipos[11] is True                            # "otro": solo se informa
    planchas = estados(factory, Plancha)
    assert planchas == {1: True, 2: False, 3: False, 4: False, 5: False, 6: True}
    assert estados(factory, Retazo) == {1: False}
    with factory() as s:                                # nada se borró
        assert s.scalar(select(func.count()).select_from(TipoVidrio)) == 11
        assert s.scalar(select(func.count()).select_from(Pieza)) == 1
        assert s.get(Pedido, 1).estado == "PENDIENTE"
    data = json.loads(informe.read_text(encoding="utf-8"))
    assert data["estado_previo"]["tipos"] == {"7": True, "8": True, "9": True}  # 10 ya estaba inactivo
    assert data["resumen"]["planchas_desactivadas"] == 4


def test_revertir_restaura_exactamente_el_estado_previo(factory, tmp_path):
    antes = estados(factory, TipoVidrio), estados(factory, Plancha), estados(factory, Retazo)
    informe = tmp_path / "limpieza.json"
    main(["--aplicar", "--informe", str(informe)], session_factory=factory, out=io.StringIO())
    main(["--revertir", str(informe)], session_factory=factory, out=io.StringIO())
    assert (estados(factory, TipoVidrio), estados(factory, Plancha), estados(factory, Retazo)) == antes


def test_incluir_otros_desactiva_tipos_sin_patron(factory):
    with factory() as s:
        limpiar(s, aplicar=True, incluir_otros=True)
        s.commit()
    assert estados(factory, TipoVidrio)[11] is False


def test_aplicar_sin_informe_se_rechaza(factory):
    with pytest.raises(SystemExit):
        main(["--aplicar"], session_factory=factory, out=io.StringIO())


def test_detecta_catalogo_incompleto(factory):
    with factory() as s:
        s.get(TipoVidrio, 4).estado = False
        s.delete(s.get(TipoVidrioEspesor, (1, Decimal("12"))))
        s.flush()
        faltante = verificar_catalogo(s)
    assert "Catedral: inactivo" in faltante
    assert "Incoloro 12 mm: combinación ausente" in faltante
