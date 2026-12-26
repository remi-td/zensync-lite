from simulate_surplus import INTERVALS, simulate


def test_constant_surplus_converges():
    for interval in INTERVALS:
        old = simulate(interval, True, "constant")
        new = simulate(interval, False, "constant")
        assert new["tail"] == 0
        assert new["export"] < old["export"] * .05
        assert new["writes"] == 1
        assert new["grid_charge"] == 0


def test_disturbances_and_protection():
    for interval in INTERVALS:
        assert simulate(interval, scenario="night")["charge"] == 0
        assert simulate(interval, scenario="missing")["degraded"] > 0
        assert simulate(interval, scenario="restricted")["writes"] == 1
        assert simulate(interval, scenario="recovery")["recovery"] > 0
        assert simulate(interval, scenario="failure")["failures"] == 1
        assert simulate(interval, scenario="ceiling")["soc"] <= 95.02
        assert simulate(interval, scenario="floor")["soc"] >= 14.98
