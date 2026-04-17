"""A/B routing: детерминированный bucket по user_id (stage 2.4).

Тестируется чистая функция pick_character_deterministic без БД —
весовая арифметика и фильтрация shadow/inactive.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.pipeline.gate import pick_character_deterministic


@dataclass
class FakeCharacter:
    id: int
    is_active: bool = True
    is_shadow: bool = False
    traffic_share: Decimal | float | None = Decimal("0.50")


# ─── Stability ─────────────────────────────────────────────────────────


def test_same_user_id_same_character():
    chars = [
        FakeCharacter(id=1, traffic_share=Decimal("0.50")),
        FakeCharacter(id=2, traffic_share=Decimal("0.50")),
    ]
    picks = {pick_character_deterministic(42, chars).id for _ in range(10)}
    assert len(picks) == 1


def test_different_user_ids_can_hit_both_characters():
    chars = [
        FakeCharacter(id=1, traffic_share=Decimal("0.50")),
        FakeCharacter(id=2, traffic_share=Decimal("0.50")),
    ]
    ids = {pick_character_deterministic(u, chars).id for u in range(1000)}
    assert ids == {1, 2}


# ─── Distribution ──────────────────────────────────────────────────────


def test_equal_weights_roughly_equal_distribution():
    chars = [
        FakeCharacter(id=1, traffic_share=Decimal("0.50")),
        FakeCharacter(id=2, traffic_share=Decimal("0.50")),
    ]
    counts = {1: 0, 2: 0}
    for u in range(1, 1001):
        counts[pick_character_deterministic(u, chars).id] += 1
    # Критерий приёмки: разница ≤10% от 1000 = 100
    assert abs(counts[1] - counts[2]) <= 100, counts


def test_weighted_distribution_matches_ratio():
    chars = [
        FakeCharacter(id=1, traffic_share=Decimal("0.30")),
        FakeCharacter(id=2, traffic_share=Decimal("0.70")),
    ]
    counts = {1: 0, 2: 0}
    for u in range(1000):
        counts[pick_character_deterministic(u, chars).id] += 1
    # 30/70 ± tolerance (user_id%100 даёт точные 30/70 при N=1000)
    assert 280 <= counts[1] <= 320
    assert 680 <= counts[2] <= 720


# ─── Filters ───────────────────────────────────────────────────────────


def test_shadow_characters_excluded():
    chars = [
        FakeCharacter(id=1, is_shadow=True, traffic_share=Decimal("0.50")),
        FakeCharacter(id=2, traffic_share=Decimal("0.50")),
    ]
    for u in range(50):
        assert pick_character_deterministic(u, chars).id == 2


def test_inactive_characters_excluded():
    chars = [
        FakeCharacter(id=1, is_active=False, traffic_share=Decimal("0.50")),
        FakeCharacter(id=2, traffic_share=Decimal("0.50")),
    ]
    for u in range(50):
        assert pick_character_deterministic(u, chars).id == 2


def test_no_active_returns_none():
    chars = [FakeCharacter(id=1, is_active=False)]
    assert pick_character_deterministic(0, chars) is None
    assert pick_character_deterministic(999, []) is None


def test_zero_traffic_share_still_picked_if_active():
    """is_active=true, traffic_share=0 — minimum weight 1, редко, но возможен."""
    chars = [FakeCharacter(id=1, traffic_share=Decimal("0"))]
    assert pick_character_deterministic(0, chars).id == 1


# ─── Sticky semantics (на уровне тестов — один и тот же user_id) ───────


def test_sticky_across_sessions_same_user():
    """10 «сессий» от одного user_id → тот же character (пока веса не менялись)."""
    chars = [
        FakeCharacter(id=1, traffic_share=Decimal("0.50")),
        FakeCharacter(id=2, traffic_share=Decimal("0.50")),
    ]
    chosen = {pick_character_deterministic(777, chars).id for _ in range(10)}
    assert len(chosen) == 1
