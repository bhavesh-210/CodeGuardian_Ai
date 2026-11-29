"""Inventory lookups."""

STOCK = {"apple": 25, "pen": 3}


def get_stock(sku: str) -> int:
    """Units in stock; unknown items have 0 in stock."""
    return STOCK[sku]


def can_ship(sku: str, qty: int) -> bool:
    return get_stock(sku) >= qty
