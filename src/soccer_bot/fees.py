import math


def taker_fee_cents(price_cents: int) -> int:
    p = price_cents / 100
    return math.ceil(0.07 * p * (1 - p) * 100)


def complementary_arb_edge_cents(
    yes_ask: int, no_ask: int, *, mode: str = "maker", buffer_cents: int = 1
) -> int:
    gross = 100 - (yes_ask + no_ask)
    if mode == "maker":
        net = gross - buffer_cents
    else:
        net = gross - taker_fee_cents(yes_ask) - taker_fee_cents(no_ask) - buffer_cents
    return net
