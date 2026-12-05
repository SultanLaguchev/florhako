import importlib.util
import sys
from pathlib import Path


def load():
    path = Path(__file__).resolve().parent.parent / "scripts" / "simulate.py"
    spec = importlib.util.spec_from_file_location("simulate", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses ищут модуль по имени
    spec.loader.exec_module(module)
    return module


def test_short_simulation_is_deterministic_and_reduces_waste():
    sim = load()
    a = sim.simulate("with", 2, days=6, orders_per_day=8, seed=1)
    b = sim.simulate("without", 0, days=6, orders_per_day=8, seed=1)
    assert a.orders + a.lost_orders == b.orders + b.lost_orders == 48
    assert a.wasted_stems <= b.wasted_stems
    assert sim.simulate("with", 2, days=6, orders_per_day=8, seed=1).revenue == a.revenue
