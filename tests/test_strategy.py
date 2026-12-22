from app.strategy import decide, hit_floor

def test_undercut():
    assert decide(10000, 9500, 8000, 12000, 1).new_price == 9499

def test_floor():
    assert decide(10000, 7000, 8000, 12000, 1).new_price == 8000

def test_raise_when_too_cheap():
    assert decide(8000, 9500, 8000, 12000, 10).new_price == 9490

def test_no_competitors():
    assert decide(9000, None, 8000, 12000).new_price == 12000

def test_no_change():
    assert decide(9499, 9500, 8000, 12000, 1).new_price is None

def test_no_min_skips():
    assert decide(9000, 8000, None, 12000).new_price is None


def test_hit_floor():
    assert hit_floor(1200, 1200, 1)       # конкурент на нашем минимуме
    assert hit_floor(1150, 1200, 1)       # конкурент ниже минимума
    assert not hit_floor(1201, 1200, 1)   # ещё можно встать на 1200
    assert not hit_floor(None, 1200, 1)
    assert not hit_floor(1100, None, 1)


def test_above_max_comes_down():
    # мы одни по 2400, а «Макс» 1800 -> опускаемся до 1800
    d = decide(2400, 2400, 1400, 1800, 1)
    assert d.new_price == 1800


def test_stock_goes_to_first_store_only():
    import json
    from app.kaspi_client import _availabilities
    prod = {"avail_json": json.dumps([{"storeId": "1_PP2", "stockCount": 1, "available": "yes"},
                                      {"storeId": "1_PP1", "stockCount": 1, "available": "yes"}])}
    av = _availabilities(prod, 1)
    assert sum(a["stockCount"] for a in av) == 1
    assert av[0]["storeId"] == "1_PP1" and av[0]["available"] == "yes"
    assert av[1]["available"] == "no"
