"""Shopping cart that uses pricing.py (multi-file bug path)."""
from .pricing import line_price


class Cart:
    def __init__(self):
        self.lines: dict[str, tuple[float, int]] = {}

    def add(self, sku: str, unit_price: float, qty: int = 1) -> None:
        if qty <= 0:
            raise ValueError("qty must be positive")
        price, old_qty = self.lines.get(sku, (unit_price, 0))
        self.lines[sku] = (price, old_qty + qty)

    def total(self) -> float:
        return round(sum(line_price(p, q) for p, q in self.lines.values()), 2)
