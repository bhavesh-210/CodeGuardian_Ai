import pytest

from shop.cart import Cart
from shop.inventory import can_ship, get_stock
from shop.pricing import bulk_discount, line_price


def test_no_discount_for_small_orders():
    assert bulk_discount(3) == 0.0


def test_bulk_discount_at_threshold():
    assert bulk_discount(10) == 0.10


def test_bulk_discount_above_threshold():
    assert bulk_discount(25) == 0.10


def test_line_price_small():
    assert line_price(2.0, 3) == 6.0


def test_cart_total_with_bulk_line():
    cart = Cart()
    cart.add("pen", 1.0, 10)
    cart.add("apple", 0.5, 2)
    assert cart.total() == 10.0  # 10 pens at 10% off = 9.0, plus 1.0 of apples


def test_cart_rejects_zero_qty():
    with pytest.raises(ValueError):
        Cart().add("pen", 1.0, 0)


def test_stock_known_item():
    assert get_stock("apple") == 25


def test_stock_unknown_item_is_zero():
    assert get_stock("banana") == 0


def test_can_ship_unknown_item():
    assert can_ship("banana", 1) is False
