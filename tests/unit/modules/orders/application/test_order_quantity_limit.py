import pytest

from app.modules.orders.application.use_cases import validate_order_quantities
from app.modules.orders.domain.exceptions import InvalidOrderException


@pytest.mark.parametrize("quantities", [[1], [499], [500], [250, 250]])
def test_valid_order_quantities(quantities):
    validate_order_quantities([{"cantidad": value} for value in quantities])


@pytest.mark.parametrize("quantities", [[-1], [0], [501], [2147483647], ["1"], [1.5], [250, 251]])
def test_invalid_order_quantities(quantities):
    with pytest.raises(InvalidOrderException):
        validate_order_quantities([{"cantidad": value} for value in quantities])
