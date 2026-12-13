from decimal import ROUND_UP, Decimal

CENT = Decimal("0.01")


def money(v: Decimal | str) -> Decimal:
    return Decimal(v).quantize(CENT, rounding=ROUND_UP)


def buyer_price(cost: Decimal, markup_percent: Decimal) -> Decimal:
    """Цена для покупателя = ваша цена в API + ваша наценка (MARKUP_PERCENT), округление вверх до цента."""
    return money(cost * (Decimal(100) + markup_percent) / Decimal(100))
