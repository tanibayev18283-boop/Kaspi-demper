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
