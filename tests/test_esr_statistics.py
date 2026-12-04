"""ESR spread across repeats is the sample standard deviation (n - 1)."""
import statistics
import pytest
from analysis.esr_analysis import aggregate
def rows(*values):
    return [{"bias_a": 0.0, "step_direction": "up", "r": {"100": value}, "flags": ""} for value in values]
def test_aggregate_uses_the_sample_standard_deviation():
    values = (0.010, 0.012, 0.011)
    (entry,) = aggregate(rows(*values), (100,))
    assert entry["n"] == 3
    assert entry["r_100_std_ohm"] == pytest.approx(statistics.stdev(values))
    assert entry["r_100_std_ohm"] > statistics.pstdev(values)
def test_aggregate_gives_no_spread_for_a_single_burst():
    (entry,) = aggregate(rows(0.010), (100,))
    assert entry["r_100_median_ohm"] == pytest.approx(0.010)
    assert entry["r_100_std_ohm"] is None
