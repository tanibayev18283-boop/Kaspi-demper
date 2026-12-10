from app import fees


def test_delivery_bands():
    assert fees.delivery(999) == round(49.14 * fees.VAT, 2)
    assert fees.delivery(1000) == round(149.14 * fees.VAT, 2)
    assert fees.delivery(9999, "city") == round(699.14 * fees.VAT, 2)
    assert fees.delivery(15000, "kz", "15") == round(1699.14 * fees.VAT, 2)
    assert fees.delivery(50000, "pickup") == 0


def test_price_gives_margin():
    for cost in (300, 1000, 4000, 8000, 30000):
        for m in (25, 100):
            p = fees.price_for_margin(cost, m, 12.5)
            assert fees.profit(p, cost, 12.5) >= cost * m / 100 - 0.01
            assert fees.profit(p - 1, cost, 12.5) < cost * m / 100 or fees.delivery(p - 1) != fees.delivery(p)


def test_commission_lookup():
    assert fees.commission_for(["Автотовары", "Жидкость для стеклоомывателя"])[0] == 12.5
    assert fees.commission_for(["нет такой"])[0] == fees.DEFAULT_COMMISSION
