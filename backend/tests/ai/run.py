"""AI test set runner (#41): is this prompt, model and code as accurate as the last one?

    uv run --locked python tests/ai/run.py --mock            # free; checks runner and code
    uv run --locked python tests/ai/run.py --live            # real calls, needs ANTHROPIC_API_KEY
    uv run --locked python tests/ai/run.py --live --report report.json --update-baseline

Each case in `cases.jsonl` goes through `llm.analyze_request` and the code checks; the
results are compared with `expected`. `--mock` answers each case with what a perfect model
would say (built from `expected`, verbatim from the email), so it must score 100%: a miss
means the code checks and the expectations disagree. `--live` is scored against the
thresholds and against `baseline.json`; the exit code is 1 when a gate fails.

Run from `backend/`. Prints ids and scores only, never email text.
"""

import argparse
import json
import re
import sys
import uuid
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from deeco.core.config import Settings
from deeco.modules.channels import llm
from deeco.modules.channels.analysis import (
    FIELDS,
    REQUEST_TYPES,
    RequestAnalysis,
    parse_date_text,
)
from deeco.modules.channels.mock_llm import FixedTransport
from deeco.modules.directory import service as directory_service

HERE = Path(__file__).parent
CASES = HERE / "cases.jsonl"
BASELINE = HERE / "baseline.json"

# Vietnam has no daylight saving time.
ICT = timezone(timedelta(hours=7))

SOURCES = ("synthetic", "bebee", "staff_correction")
LANGUAGES = ("vi", "en", "other")
SCORED_FIELDS = (
    "vehicle_type",
    "vehicle_owner",
    "vehicle_model",
    "plate",
    "start_date",
    "end_date",
    "notice_number",
    "language",
)
NULLABLE = (
    "vehicle_type",
    "vehicle_owner",
    "vehicle_model",
    "plate",
    "start_date",
    "end_date",
    "notice_number",
)

VEHICLE_KEYS = ("vehicle_type", "vehicle_owner", "vehicle_model", "plate")
OPTIONAL_KEYS = ("vehicle_counts", "vehicles", "owner_email", "owner_is_sender", "withdrawn")

# Proposed in #41, to agree with the product owner before Gate 3.
THRESHOLDS = {
    "type_accuracy": 0.90,
    "type_accuracy_vi": 0.85,
    "type_accuracy_en": 0.85,
    "plate_accuracy": 0.95,
}
ZERO = ("hallucinated_plate", "hallucinated_notice_number", "invalid")
# A drop of up to one case against the baseline is run-to-run noise.
TOLERANCE_CASES = 1

# USD per million tokens, Claude Haiku 5.5 (prompts up to 100K tokens).
PRICE_IN, PRICE_OUT = 0.10, 0.50


# Cases


def load_cases(path: Path = CASES) -> list[dict]:
    cases = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip():
            case = json.loads(line)
            problems = validate_case(case)
            if problems:
                raise ValueError(f"{path.name}:{number} {case.get('id')}: {'; '.join(problems)}")
            cases.append(case)
    ids = Counter(c["id"] for c in cases)
    duplicates = [i for i, n in ids.items() if n > 1]
    if duplicates:
        raise ValueError(f"duplicate case ids: {duplicates}")
    return cases


def validate_case(case: dict) -> list[str]:
    problems = []
    for key in ("id", "source", "language", "tags", "received_at", "subject", "body", "expected"):
        if key not in case:
            problems.append(f"missing {key}")
    if problems:
        return problems
    if case["source"] not in SOURCES:
        problems.append(f"unknown source {case['source']}")
    if case["language"] not in LANGUAGES:
        problems.append(f"unknown language {case['language']}")
    expected = case["expected"]
    keys = {"type", *NULLABLE, "date_ambiguous", "language", "missing_fields"}
    # Optional, scored where a case says: how many vehicles per type (analyze_request.v3),
    # each vehicle's details when there are several (v4), and the owner's email and whether
    # the vehicle is the sender's own (v5).
    if set(expected) - set(OPTIONAL_KEYS) != keys:
        problems.append(f"expected keys must be {sorted(keys)} (and {', '.join(OPTIONAL_KEYS)})")
        return problems
    if not isinstance(expected.get("owner_is_sender", False), bool):
        problems.append("owner_is_sender must be true or false")
    if not isinstance(expected.get("withdrawn", False), bool):
        problems.append("withdrawn must be true or false")
    for item in expected.get("vehicles", []):
        if set(item) != set(VEHICLE_KEYS) or item["vehicle_type"] not in (None, "car", "scooter"):
            problems.append(f"vehicles items need {', '.join(VEHICLE_KEYS)}")
        elif item["plate"] is not None and item["plate"] != directory_service.normalize_plate(
            item["plate"]
        ):
            problems.append("vehicle plates must be normalised")
    for item in expected.get("vehicle_counts", []):
        if (
            set(item) != {"vehicle_type", "count", "text"}
            or item["vehicle_type"] not in ("car", "scooter")
            or not isinstance(item["count"], int)
            or item["text"] not in case["body"]
        ):
            problems.append("vehicle_counts items need vehicle_type, count and text from the body")
    if expected["type"] not in REQUEST_TYPES:
        problems.append(f"unknown type {expected['type']}")
    if expected["vehicle_type"] not in (None, "car", "scooter"):
        problems.append("vehicle_type must be car, scooter or null")
    if expected["plate"] is not None and expected["plate"] != directory_service.normalize_plate(
        expected["plate"]
    ):
        problems.append("plate must be normalised")
    for name in ("start_date", "end_date"):
        if expected[name] is not None:
            try:
                date.fromisoformat(expected[name])
            except ValueError:
                problems.append(f"{name} must be YYYY-MM-DD")
    if any(f not in FIELDS for f in expected["missing_fields"]):
        problems.append("unknown field in missing_fields")
    for message in case.get("thread", []):
        if message.get("direction") not in ("in", "out") or not isinstance(
            message.get("text"), str
        ):
            problems.append("thread items need direction in/out and text")
    return problems


def today_for(case: dict) -> date:
    received = datetime.fromisoformat(case["received_at"].replace("Z", "+00:00"))
    return received.astimezone(ICT).date()


def thread_of(case: dict) -> list[llm.PriorMessage]:
    return [llm.PriorMessage(m["direction"], m["text"]) for m in case.get("thread", [])]


# Mock answers: what a perfect model returns for a case


def mock_answer(case: dict) -> dict:
    expected = case["expected"]
    today = today_for(case)
    _, source = llm.build_input(case["subject"], case["body"], thread_of(case), today)
    answer = {
        "type": expected["type"],
        "summary": "Mock summary.",
        "summary_en": "Mock summary.",
        "language": expected["language"],
        "vehicle_type": expected["vehicle_type"],
        # Expected owner and model are written exactly as in the email.
        "vehicle_owner_text": expected["vehicle_owner"],
        "owner_email_text": expected.get("owner_email"),
        "owner_is_sender": expected.get("owner_is_sender", False),
        "withdrawn": expected.get("withdrawn", False),
        "vehicle_model_text": expected["vehicle_model"],
        "plate_text": _verbatim_plate(expected["plate"], source),
        "start_date_text": _verbatim_date(expected["start_date"], source, today),
        "end_date_text": _verbatim_date(expected["end_date"], source, today),
        "relative_start_date": None,
        "relative_end_date": None,
        "notice_number": expected["notice_number"],
        "missing_fields": expected["missing_fields"],
        "unclear": False,
        "vehicle_counts": [
            {"vehicle_type": c["vehicle_type"], "count": c["count"], "count_text": c["text"]}
            for c in expected.get("vehicle_counts", [])
        ],
        "vehicles": [
            {
                "vehicle_type": v["vehicle_type"],
                "vehicle_owner_text": v["vehicle_owner"],
                "owner_email_text": None,
                "owner_is_sender": False,
                "vehicle_model_text": v["vehicle_model"],
                "plate_text": _verbatim_plate(v["plate"], source),
            }
            for v in expected.get("vehicles", [])
        ],
    }
    if expected["date_ambiguous"]:
        token = next((t for t, v in _date_tokens(source, today) if v.ambiguous), None)
        field = "end_date_text" if expected["type"] == "cancel_space" else "start_date_text"
        answer[field] = token
    answer.update(case.get("mock", {}))
    return answer


def _verbatim_plate(plate: str | None, source: str) -> str | None:
    """The shortest piece of the email that normalises to the expected plate."""
    if plate is None:
        return None
    for length in range(len(plate), len(plate) + 8):
        for start in range(len(source) - length + 1):
            piece = source[start : start + length]
            if directory_service.normalize_plate(piece) == plate:
                return piece
    return plate


_DATE_TOKEN = re.compile(
    r"(?:ng[aà]y\s*)?\d{1,2}(?:\s*th[aá]ng\s*\d{1,2}(?:\s*n[aă]m\s*\d{4})?"
    r"|\s*[/.\-]\s*\d{1,2}(?:\s*[/.\-]\s*\d{2,4})?"
    r"|(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}(?:\s+\d{4})?)",
    re.IGNORECASE,
)


def _date_tokens(source: str, today: date) -> list[tuple[str, Any]]:
    return [(m.group(0), parse_date_text(m.group(0), today)) for m in _DATE_TOKEN.finditer(source)]


def _verbatim_date(value: str | None, source: str, today: date) -> str | None:
    if value is None:
        return None
    wanted = date.fromisoformat(value)
    return next((t for t, v in _date_tokens(source, today) if v.value == wanted), None)


# Running


def predicted(analysis: RequestAnalysis) -> dict:
    x = analysis.extracted
    return {
        "type": analysis.type,
        "language": analysis.language,
        "vehicle_type": x.vehicle_type,
        "vehicle_owner": x.vehicle_owner,
        "owner_email": x.owner_email,
        "owner_is_sender": x.owner_is_sender,
        "withdrawn": x.withdrawn,
        "vehicle_model": x.vehicle_model,
        "plate": x.plate.normalized if x.plate else None,
        "start_date": x.start_date.value.isoformat()
        if x.start_date and x.start_date.value
        else None,
        "end_date": x.end_date.value.isoformat() if x.end_date and x.end_date.value else None,
        "date_ambiguous": bool(
            (x.start_date and x.start_date.ambiguous) or (x.end_date and x.end_date.ambiguous)
        ),
        "notice_number": x.notice_number,
        "missing_fields": sorted(x.missing_fields),
        "vehicle_counts": sorted((c.vehicle_type, c.count) for c in x.vehicle_counts),
        "vehicles": [
            {
                "vehicle_type": v.vehicle_type,
                "vehicle_owner": v.vehicle_owner,
                "vehicle_model": v.vehicle_model,
                "plate": v.plate.normalized if v.plate else None,
            }
            for v in x.vehicles
        ],
        "not_found": x.not_found,
    }


class CountingTransport:
    """Adds up the tokens the API reports, around the real or the mock transport."""

    def __init__(self, inner: llm.Transport) -> None:
        self.inner = inner
        self.input_tokens = self.output_tokens = 0

    def create(self, **params: Any) -> Any:
        response = self.inner.create(**params)
        usage = getattr(response, "usage", None)
        self.input_tokens += getattr(usage, "input_tokens", 0) or 0
        self.output_tokens += getattr(usage, "output_tokens", 0) or 0
        return response


def run_case(case: dict, settings: Settings, mode: str) -> dict:
    inner = FixedTransport(mock_answer(case)) if mode == "mock" else llm.default_transport(settings)
    transport = CountingTransport(inner)
    try:
        analysis = llm.analyze_request(
            None,
            llm.LlmContext(tenant_id=uuid.UUID(int=0)),
            subject=case["subject"],
            body=case["body"],
            thread_context=thread_of(case),
            today=today_for(case),
            settings=settings,
            transport=transport,
        )
        outcome: dict = {"predicted": predicted(analysis)}
    except llm.LlmError as exc:
        outcome = {"error": exc.reason, "error_type": exc.error_type}
    return {
        "id": case["id"],
        **outcome,
        "input_tokens": transport.input_tokens,
        "output_tokens": transport.output_tokens,
    }


def _same(field: str, want: Any, got: Any) -> bool:
    if field == "notice_number" and want is not None and got is not None:
        return want.strip().casefold() == got.strip().casefold()
    if field == "missing_fields":
        return sorted(want) == sorted(got)
    if field == "vehicle_counts":
        return sorted((c["vehicle_type"], c["count"]) for c in want) == got
    return want == got


def score(cases: list[dict], results: list[dict]) -> dict:
    by_id = {r["id"]: r for r in results}
    type_hits: dict[str, list[bool]] = defaultdict(list)
    confusion: dict[str, Counter] = defaultdict(Counter)
    fields: dict[str, list[bool]] = defaultdict(list)
    hallucinated: Counter = Counter()
    failures = []
    invalid = not_found = 0
    for case in cases:
        result = by_id[case["id"]]
        expected = case["expected"]
        if "error" in result:
            invalid += 1
            type_hits["all"].append(False)
            type_hits[case["language"]].append(False)
            confusion[expected["type"]]["(no answer)"] += 1
            failures.append({"id": case["id"], "error": result["error_type"]})
            continue
        got = result["predicted"]
        hit = got["type"] == expected["type"]
        for key in ("all", case["language"], f"type:{expected['type']}"):
            type_hits[key].append(hit)
        confusion[expected["type"]][got["type"]] += 1
        wrong = [] if hit else ["type"]
        for field in (*SCORED_FIELDS, "date_ambiguous", "missing_fields"):
            same = _same(field, expected[field], got[field])
            if field == "plate":
                # Plate accuracy counts only cases with a plate (#41).
                if expected["plate"] is not None:
                    fields["plate"].append(same)
            else:
                fields[field].append(same)
            if not same:
                wrong.append(field)
            if field in NULLABLE and expected[field] is None and got[field] is not None:
                hallucinated[field] += 1
        for field in OPTIONAL_KEYS:
            if field in expected:
                same = _same(field, expected[field], got[field])
                fields[field].append(same)
                if not same:
                    wrong.append(field)
        not_found += len(got["not_found"])
        if wrong:
            failures.append({"id": case["id"], "wrong": wrong})

    def rate(values: list[bool]) -> float | None:
        return round(sum(values) / len(values), 4) if values else None

    metrics = {
        "cases": len(cases),
        "type_accuracy": rate(type_hits["all"]),
        **{f"type_accuracy_{lang}": rate(type_hits[lang]) for lang in LANGUAGES},
        **{f"type_accuracy:{t}": rate(type_hits[f"type:{t}"]) for t in REQUEST_TYPES},
        **{f"{f}_accuracy": rate(v) for f, v in sorted(fields.items())},
        **{f"hallucinated_{f}": hallucinated[f] for f in NULLABLE},
        "not_found_removed": not_found,
        "invalid": invalid,
    }
    tokens_in = sum(r["input_tokens"] for r in results)
    tokens_out = sum(r["output_tokens"] for r in results)
    return {
        "metrics": metrics,
        "confusion": {k: dict(v) for k, v in sorted(confusion.items())},
        "failures": failures,
        "tokens": {"input": tokens_in, "output": tokens_out},
        "cost_usd": round((tokens_in * PRICE_IN + tokens_out * PRICE_OUT) / 1_000_000, 4),
    }


def gates(report: dict, mode: str, baseline: dict | None) -> list[str]:
    m = report["metrics"]
    problems = []
    if mode == "mock":
        # A perfect answer must survive the code checks unchanged.
        if report["failures"]:
            problems.append(f"mock run must be perfect; failing cases: {report['failures']}")
        return problems
    for name, minimum in THRESHOLDS.items():
        if m.get(name) is not None and m[name] < minimum:
            problems.append(f"{name} {m[name]:.2%} is below {minimum:.0%}")
    for name in ZERO:
        if m[name]:
            problems.append(f"{name} is {m[name]}, must be 0")
    if baseline:
        tolerance = TOLERANCE_CASES / max(m["cases"], 1)
        for name, old in baseline.get("metrics", {}).items():
            new = m.get(name)
            if name.endswith("accuracy") and isinstance(old, float) and isinstance(new, float):
                if new < old - tolerance:
                    problems.append(f"{name} dropped from {old:.2%} to {new:.2%}")
    return problems


def run(mode: str, cases: list[dict], settings: Settings) -> dict:
    results = [run_case(case, settings, mode) for case in cases]
    report = score(cases, results)
    report.update(
        {
            "mode": mode,
            "model": "mock"
            if mode == "mock"
            else (settings.llm_model_analyze_request or settings.llm_model),
            "prompt_version": llm.ANALYZE_PROMPT_VERSION,
            "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
    )
    return report


def print_report(report: dict, problems: list[str]) -> None:
    m = report["metrics"]
    print(
        f"AI test set: {m['cases']} cases, mode {report['mode']}, model {report['model']}, "
        f"prompt {report['prompt_version']}"
    )
    for name, value in m.items():
        if name == "cases":
            continue
        shown = f"{value:.1%}" if isinstance(value, float) else value
        print(f"  {name:<32} {shown}")
    print(
        f"  tokens in/out {report['tokens']['input']}/{report['tokens']['output']}, "
        f"cost ${report['cost_usd']}"
    )
    if report["failures"]:
        print("Cases with a wrong value:")
        for failure in report["failures"]:
            print(f"  {failure['id']}: {failure.get('wrong') or failure.get('error')}")
    print("Confusion (expected -> got):")
    for want, got in report["confusion"].items():
        print(f"  {want}: {got}")
    print("FAIL:\n  " + "\n  ".join(problems) if problems else "PASS")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--mock", action="store_true", help="perfect answers, no API calls")
    group.add_argument("--live", action="store_true", help="real calls to Claude")
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--report", type=Path, help="write the JSON report here")
    parser.add_argument("--update-baseline", action="store_true", help="live only")
    args = parser.parse_args(argv)
    mode = "mock" if args.mock else "live"

    settings = Settings(mock_llm=False) if mode == "live" else Settings(_env_file=None)
    if mode == "live" and not (
        settings.anthropic_api_key and settings.anthropic_api_key.get_secret_value()
    ):
        print("--live needs ANTHROPIC_API_KEY (environment or backend/.env)", file=sys.stderr)
        return 2
    cases = load_cases(args.cases)
    baseline = (
        json.loads(BASELINE.read_text(encoding="utf-8")).get("live") if BASELINE.exists() else None
    )
    report = run(mode, cases, settings)
    problems = gates(report, mode, baseline)
    print_report(report, problems)
    if args.report:
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.update_baseline and mode == "live" and not problems:
        keep = {
            k: v for k, v in report.items() if k in ("model", "prompt_version", "run_at", "metrics")
        }
        BASELINE.write_text(json.dumps({"live": keep}, indent=2) + "\n", encoding="utf-8")
        print(f"Baseline updated: {BASELINE.name}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
