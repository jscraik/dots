"""Assign the Linux validation suite using per-case CircleCI durations."""

import argparse
import hashlib
import json
import sys
import unittest
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from statistics import median_high


TIMINGS = Path(__file__).resolve().parents[1] / ".circleci/test-durations.json"
PREFLIGHT = (
    ("test_hook_active_turn.", ""),
    ("test_hook_handlers.", ".test_raw_api_merge_accepts_only_the_receipt_target"),
    (
        "test_installation_route.",
        ".test_partial_cutover_rolls_back_without_resuming_activation",
    ),
    (
        "test_installation_route.",
        ".test_policy_transition_preserves_selected_preferences_and_exact_rollback",
    ),
)


def cases(suite: unittest.TestSuite) -> Iterator[unittest.TestCase]:
    for case in suite:
        if isinstance(case, unittest.TestSuite):
            yield from cases(case)
        else:
            yield case


def preflight(catalog: list[str]) -> list[str]:
    ordered = []
    for module, method in PREFLIGHT:
        matches = [
            case
            for case in catalog
            if case.startswith(module) and case.endswith(method)
        ]
        if not matches or (method and len(matches) != 1):
            raise ValueError(f"Missing or ambiguous CI preflight: {module}{method}")
        ordered.extend(matches)
    if len(set(ordered)) != len(ordered):
        raise ValueError("CI preflight selectors overlap")
    return ordered


def read_timings() -> tuple[dict[str, int], str, int]:
    manifest = json.loads(TIMINGS.read_text())
    values = manifest["milliseconds"]
    if not valid_timings(values):
        raise ValueError("Expected a nonempty map of test IDs to milliseconds")
    catalog_digest = manifest["catalog_sha256"]
    if not isinstance(catalog_digest, str) or len(catalog_digest) != 64:
        raise ValueError("Expected an ordered test catalog digest")
    reserve = manifest.get("shard_zero_reserve_milliseconds", 0)
    if type(reserve) is not int or reserve < 0:
        raise ValueError("Expected a nonnegative shard zero reserve")
    return values, catalog_digest, reserve


def valid_timings(values: object) -> bool:
    return (
        isinstance(values, dict)
        and bool(values)
        and all(
            key and type(value) is int and value >= 0 for key, value in values.items()
        )
    )


def verify_catalog(catalog: list[str], expected: str) -> None:
    actual = catalog_digest(catalog)
    if actual != expected:
        raise ValueError(
            f"CI discovery does not match the locked catalog: expected {expected}, "
            f"got {actual}. Inspect the changes with --plan before updating the catalog."
        )


def catalog_digest(catalog: list[str]) -> str:
    return hashlib.sha256(json.dumps(catalog).encode()).hexdigest()


def assignment(
    catalog: list[str],
    total: int,
    weights: dict[str, int],
    first: list[str],
    reserve: int = 0,
) -> list[list[str]]:
    remaining = [case for case in catalog if case not in first]
    if not 1 <= total <= len(remaining):
        raise ValueError("Invalid or empty CI partition")
    groups = [first.copy(), *([] for _ in range(total - 1))]
    locations = least_loaded(remaining, first, weights, total, reserve)
    for case in remaining:
        groups[locations[case]].append(case)
    return groups


def least_loaded(
    remaining: list[str],
    first: list[str],
    weights: dict[str, int],
    total: int,
    reserve: int,
) -> dict[str, int]:
    fallback = median_high(weights.values())
    loads = [sum(weights.get(case, fallback) for case in first)] + [0] * (total - 1)
    loads[0] += reserve
    return place_cases(remaining, weights, loads, fallback)


def place_cases(
    remaining: list[str], weights: dict[str, int], loads: list[int], fallback: int
) -> dict[str, int]:
    locations = {}
    module_loads: dict[str, list[int]] = {}
    ordered = sorted(remaining, key=lambda name: (-weights.get(name, fallback), name))
    for case in ordered:
        duration = weights.get(case, fallback)
        module = case.partition(".")[0]
        related = module_loads.setdefault(module, [0] * len(loads))
        node = select_node(loads, related, duration)
        loads[node] += duration
        related[node] += duration
        locations[case] = node
    return locations


def select_node(loads: list[int], related: list[int], duration: int) -> int:
    # Shared fixtures can slow down together. Cap the penalty at one case
    # so short cases can still fill gaps in the overall load.
    return min(range(len(loads)), key=lambda i: loads[i] + min(related[i], duration))


def verify_assignment(catalog: list[str], groups: list[list[str]]) -> None:
    actual = Counter(case for group in groups for case in group)
    if len(actual) != len(catalog) or any(count != 1 for count in actual.values()):
        raise ValueError("Shard plan must assign each discovered test exactly once")
    if actual.keys() != set(catalog) or any(not group for group in groups):
        raise ValueError("Shard plan has foreign IDs or empty partitions")


class ShardResult(unittest.TextTestResult):
    """Record the test cases that actually reach unittest's stop callback."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.completed: Counter[str] = Counter()

    def stopTest(self, test: unittest.TestCase) -> None:
        super().stopTest(test)
        self.completed[test.id()] += 1


def verify_completion(selected: list[str], completed: Counter[str]) -> bool:
    expected = Counter(selected)
    for label, difference in (
        ("missing", expected - completed),
        ("unexpected or duplicated", completed - expected),
    ):
        for case, count in sorted(difference.items()):
            print(f"CI completion {label} ({count}): {case}", file=sys.stderr)
    return expected == completed


def run_selected(selected: list[str], discovered: dict[str, unittest.TestCase]) -> int:
    runner = unittest.TextTestRunner(
        verbosity=2, failfast=True, durations=0, resultclass=ShardResult
    )
    result = runner.run(unittest.TestSuite(discovered[case] for case in selected))
    if not isinstance(result, ShardResult):
        raise RuntimeError("CI runner returned no completion record")
    complete = verify_completion(selected, result.completed)
    return int(not (complete and result.wasSuccessful()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", type=int)
    parser.add_argument("total", type=int)
    parser.add_argument(
        "--plan", action="store_true", help="print the catalog and assignments"
    )
    args = parser.parse_args()
    if not 0 <= args.node < args.total:
        parser.error("invalid shard index")
    return plan_or_run(args.node, args.total, show_plan=args.plan)


def plan_or_run(node: int, total: int, *, show_plan: bool) -> int:
    discovered = list(cases(unittest.defaultTestLoader.discover("tests")))
    catalog = [case.id() for case in discovered]
    weights, expected, reserve = read_timings()
    groups = assignment(catalog, total, weights, preflight(catalog), reserve)
    verify_assignment(catalog, groups)
    if show_plan:
        print_plan(catalog, groups)
        return 0
    verify_catalog(catalog, expected)
    return execute(node, groups, dict(zip(catalog, discovered, strict=True)))


def print_plan(catalog: list[str], groups: list[list[str]]) -> None:
    print(
        json.dumps(
            {
                "catalog": catalog,
                "catalog_sha256": catalog_digest(catalog),
                "assignments": groups,
            }
        )
    )


def execute(
    node: int, groups: list[list[str]], discovered: dict[str, unittest.TestCase]
) -> int:
    selected = groups[node]
    plan_digest = hashlib.sha256(json.dumps(groups).encode()).hexdigest()
    print(
        f"CI partition {node + 1}/{len(groups)}: {len(selected)}/{len(discovered)} "
        f"discovered tests (assignment sha256 {plan_digest})",
        flush=True,
    )
    return run_selected(selected, discovered)


if __name__ == "__main__":
    raise SystemExit(main())
