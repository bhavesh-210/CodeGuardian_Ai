"""Pricing rules for the demo shop."""

BULK_THRESHOLD = 10
BULK_RATE = 0.10  # 10% off


def bulk_discount(qty: int) -> float:
    """Discount rate for an order line. Bulk rate applies from BULK_THRESHOLD items upward."""
    if qty > BULK_THRESHOLD:
        return BULK_RATE
    return 0.0


def line_price(unit_price: float, qty: int) -> float:
    gross = unit_price * qty
    return round(gross * (1 - bulk_discount(qty)), 2)
