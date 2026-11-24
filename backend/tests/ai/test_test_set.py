"""The AI test set (#41) in mock mode, on every pull request: the cases are well formed and
cover what #41 asks for, and a perfect answer survives the code checks unchanged."""

import copy
import importlib.util
import sys
from collections import Counter
from pathlib import Path

import pytest

from deeco.core.config import Settings
from deeco.modules.channels.analysis import REQUEST_TYPES

_spec = importlib.util.spec_from_file_location("ai_test_set_run", Path(__file__).parent / "run.py")
runner = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = runner
_spec.loader.exec_module(runner)

CASES = runner.load_cases()
SETTINGS = Settings(_env_file=None)


def tagged(tag: str) -> list[dict]:
    return [c for c in CASES if tag in c["tags"]]


def test_at_least_40_cases() -> None:
    assert len(CASES) >= 40


@pytest.mark.parametrize("request_type", REQUEST_TYPES)
@pytest.mark.parametrize("language", ["vi", "en"])
def test_every_type_has_two_cases_per_language(request_type: str, language: str) -> None:
    count = Counter((c["expected"]["type"], c["language"]) for c in CASES)
    assert count[(request_type, language)] >= 2


def test_edge_cases_from_the_stories_are_covered() -> None:
    assert len(tagged("edge")) >= 12
    for tag in ("injection", "mixed", "forwarded", "thread", "language", "plate", "notice"):
        assert tagged(tag), tag
    relative = tagged("relative")
    assert {c["language"] for c in relative} >= {"vi", "en"}
    assert any(c["expected"]["date_ambiguous"] for c in CASES)
    assert any(c["expected"]["type"] == "other" and "not-parking" in c["tags"] for c in CASES)
    assert tagged("no-diacritics")


def test_mock_run_is_perfect() -> None:
    report = runner.run("mock", CASES, SETTINGS)
    assert runner.gates(report, "mock", None) == [], report["failures"]
    assert report["metrics"]["type_accuracy"] == 1.0
    assert report["metrics"]["invalid"] == 0


def test_mock_run_catches_a_wrong_expectation() -> None:
    case = copy.deepcopy(next(c for c in CASES if c["expected"]["plate"]))
    case["expected"]["plate"] = "99Z99999"
    report = runner.run("mock", [case], SETTINGS)
    # The plate is not in the email, so grounding removes it and the case fails.
    assert report["failures"] and runner.gates(report, "mock", None)


def _live_report(**metrics) -> dict:
    base = {
        "cases": 50,
        "type_accuracy": 0.96,
        "type_accuracy_vi": 0.95,
        "type_accuracy_en": 0.97,
        "plate_accuracy": 1.0,
        "hallucinated_plate": 0,
        "hallucinated_notice_number": 0,
        "invalid": 0,
    }
    return {"metrics": {**base, **metrics}, "failures": []}


def test_live_gates_pass_at_the_thresholds() -> None:
    assert runner.gates(_live_report(), "live", None) == []


@pytest.mark.parametrize(
    "metrics",
    [
        {"type_accuracy": 0.88},
        {"type_accuracy_vi": 0.80},
        {"plate_accuracy": 0.90},
        {"hallucinated_plate": 1},
        {"hallucinated_notice_number": 1},
        {"invalid": 1},
    ],
)
def test_live_gates_fail_below_the_thresholds(metrics: dict) -> None:
    assert runner.gates(_live_report(**metrics), "live", None)


def test_live_gate_fails_on_a_drop_against_the_baseline() -> None:
    baseline = {"metrics": {"type_accuracy": 0.98}}
    # One case of 50 is noise; two are a drop.
    assert runner.gates(_live_report(type_accuracy=0.96), "live", baseline) == []
    assert runner.gates(_live_report(type_accuracy=0.94), "live", baseline)


def test_case_format_is_checked() -> None:
    case = copy.deepcopy(CASES[0])
    case["expected"]["type"] = "parking"
    case["expected"]["plate"] = "51F-123.45"
    problems = runner.validate_case(case)
    assert any("unknown type" in p for p in problems)
    assert any("normalised" in p for p in problems)


def test_staff_corrections_are_a_valid_source() -> None:
    case = {**copy.deepcopy(CASES[0]), "source": "staff_correction"}
    assert runner.validate_case(case) == []
