"""내부(가상) 그리드 — 가격 환산과 도달 판정 단위 테스트."""
from __future__ import annotations

import pytest

from core.order.virtual_grid import VirtualGrid


def test_long_grid_price_and_hit() -> None:
    g = VirtualGrid("long", leverage=10)
    assert g.calc_grid_price(100.0, 0.06) == pytest.approx(99.4)
    assert g.arm(100.0, 0.06) == pytest.approx(99.4)
    assert not g.is_hit(99.5)          # 아직 위
    assert g.is_hit(99.4)              # 정확히 닿음
    assert g.is_hit(98.0)              # 급락으로 지나침


def test_short_grid_price_and_hit() -> None:
    g = VirtualGrid("short", leverage=10)
    assert g.arm(100.0, 0.06) == pytest.approx(100.6)
    assert not g.is_hit(100.5)
    assert g.is_hit(100.6)
    assert g.is_hit(102.0)


def test_disarmed_grid_never_hits() -> None:
    g = VirtualGrid("long", leverage=1)
    assert g.arm(0.0, 0.06) == 0.0     # 포지션 없음
    assert not g.is_hit(1.0)
    g.arm(100.0, 0.06)
    g.disarm()
    assert g.level == 0.0 and not g.is_hit(1.0)


def test_is_hit_accepts_explicit_level() -> None:
    g = VirtualGrid("long", leverage=1)
    assert g.is_hit(94.0, level=94.0)
    assert not g.is_hit(95.0, level=94.0)
    assert not g.is_hit(0.0, level=94.0)
