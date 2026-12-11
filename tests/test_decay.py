"""Felejtő súly tesztek."""

from __future__ import annotations

import math

import pytest

from adaptive_lighting.learning.decay import (
    DecayingStats,
    DecayingWeight,
    decay_factor,
)

HALF_LIFE = 1000.0  # 1 s felezési idő


def test_decay_factor_halves_after_one_half_life() -> None:
    assert decay_factor(1000.0, HALF_LIFE) == pytest.approx(0.5)
    assert decay_factor(2000.0, HALF_LIFE) == pytest.approx(0.25)
    assert decay_factor(0.0, HALF_LIFE) == 1.0


def test_decay_factor_clamps_negative_elapsed() -> None:
    # Visszafelé idő nem növelheti a súlyt.
    assert decay_factor(-500.0, HALF_LIFE) == 1.0


def test_decay_factor_requires_positive_half_life() -> None:
    with pytest.raises(ValueError):
        decay_factor(100.0, 0.0)


def test_single_observation_sets_weight_to_one() -> None:
    w = DecayingWeight()
    w.observe(now_ms=0, half_life_ms=HALF_LIFE)
    assert w.weight == pytest.approx(1.0)


def test_weight_halves_over_one_half_life() -> None:
    w = DecayingWeight()
    w.observe(now_ms=0, half_life_ms=HALF_LIFE)
    # Egy felezési idő múlva fele.
    assert w.value_at(1000, HALF_LIFE) == pytest.approx(0.5)
    assert w.value_at(2000, HALF_LIFE) == pytest.approx(0.25)


def test_active_pattern_stays_high() -> None:
    # Felezési időnként egy megfigyelés -> ~2.0 körül áll be, nem megy nullára.
    w = DecayingWeight()
    last_t = 0
    for t in range(0, 21_000, 1000):
        w.observe(now_ms=t, half_life_ms=HALF_LIFE)
        last_t = t
    # Rögtön a megfigyelés után ~2.0.
    assert w.value_at(last_t, HALF_LIFE) > 1.8


def test_abandoned_pattern_fades_to_zero() -> None:
    w = DecayingWeight()
    w.observe(now_ms=0, half_life_ms=HALF_LIFE)
    # 10 felezési idő után ~0.
    assert w.value_at(10_000, HALF_LIFE) < 0.01


def test_retroactive_decay_after_gap() -> None:
    # Hosszú szünet után az első olvasás visszamenőleg csengeti le.
    w = DecayingWeight()
    w.observe(now_ms=0, half_life_ms=HALF_LIFE)
    w.observe(now_ms=0, half_life_ms=HALF_LIFE)  # weight == 2
    # 3 felezési idő kimarad: 2 * 0.5^3 = 0.25
    assert w.value_at(3000, HALF_LIFE) == pytest.approx(0.25)


def test_scale_applies_after_decay() -> None:
    w = DecayingWeight()
    w.observe(now_ms=0, half_life_ms=HALF_LIFE)  # 1.0
    # 1 felezési idő után 0.5, aztán *0.5 = 0.25
    w.scale(now_ms=1000, half_life_ms=HALF_LIFE, factor=0.5)
    assert w.weight == pytest.approx(0.25)


def test_stats_mean_and_variance() -> None:
    stats = DecayingStats()
    # Nagyon hosszú felezési idő = nincs felejtés, sima átlag/szórás.
    big = 1e12
    for x in (100.0, 200.0, 300.0):
        stats.observe(now_ms=0, half_life_ms=big, x=x)
    assert stats.mean(0, big) == pytest.approx(200.0)
    # variancia: ((100-200)^2+0+(100)^2)/3 = 20000/3
    assert stats.variance(0, big) == pytest.approx(20000.0 / 3.0)
    assert math.isclose(stats.effective_count, 3.0)


def test_stats_empty_is_safe() -> None:
    stats = DecayingStats()
    assert stats.mean(0, HALF_LIFE) == 0.0
    assert stats.variance(0, HALF_LIFE) == 0.0
    assert stats.effective_count == 0.0
