"""Auditoría 12/2026: una pieza que no cabe en ninguna plancha se rechaza al registrar."""
from decimal import Decimal as D
from unittest.mock import Mock

import pytest

from app.modules.orders.application.use_cases import validate_pieces_fit
from app.modules.orders.domain.exceptions import InvalidGeometryException
from app.modules.orders.domain.geometry import fits_in_sheet


def piece(geometria):
    return {"id_tipo_vidrio": 1, "espesor_mm": D("6.0"), "geometria": geometria}


def test_fit_tries_rotations_and_circles_use_their_diameter():
    long_bar = {"type": "RECTANGULO", "width_mm": 3000, "height_mm": 500}
    diagonal = {"type": "RECTANGULO", "width_mm": 2600, "height_mm": 100}
    assert not fits_in_sheet(long_bar, 2440, 2440)
    assert fits_in_sheet(diagonal, 2440, 2440)  # only fits turned on the diagonal
    assert fits_in_sheet({"type": "CIRCUNFERENCIA", "radius_mm": 1220}, 2440, 2440)
    assert not fits_in_sheet({"type": "CIRCUNFERENCIA", "radius_mm": 1221}, 2440, 2440)


def test_order_rejects_a_piece_that_fits_no_registered_sheet_with_a_clear_message():
    repository = Mock()
    repository.sheet_sizes.return_value = [(D("2440.00"), D("2440.00"))]
    repository.material_name.return_value = "Incoloro"
    with pytest.raises(InvalidGeometryException, match=r"La pieza 2 \(rectángulo 3000 × 500 mm\) no cabe .* Incoloro de 6 mm"):
        validate_pieces_fit(repository, [piece({"type": "RECTANGULO", "width_mm": 800, "height_mm": 600}),
                                         piece({"type": "RECTANGULO", "width_mm": 3000, "height_mm": 500})])


def test_without_registered_sheets_the_order_is_not_blocked_and_tiny_pieces_are():
    repository = Mock()
    repository.sheet_sizes.return_value = []
    validate_pieces_fit(repository, [piece({"type": "RECTANGULO", "width_mm": 3000, "height_mm": 500})])
    with pytest.raises(InvalidGeometryException, match="como mínimo 10 mm"):
        validate_pieces_fit(repository, [piece({"type": "RECTANGULO", "width_mm": 0.5, "height_mm": 0.5})])
