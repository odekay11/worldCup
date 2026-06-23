from soccer_bot.fees import taker_fee_cents, complementary_arb_edge_cents


def test_taker_fee_at_midprice():
    assert taker_fee_cents(50) == 2


def test_complementary_arb_detects_under_100_net():
    edge = complementary_arb_edge_cents(yes_ask=48, no_ask=49, mode="taker")
    assert edge == -2
