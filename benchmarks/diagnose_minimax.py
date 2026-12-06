"""Collect one search's candidate funnel and group diagnostics."""

from __future__ import annotations

import argparse
import io
import platform
import random
import sys

from collections import Counter
from dataclasses import asdict
from pathlib import Path
from pprint import pformat

from bots.minimax_bot import HeuristicMinimaxBot
from benchmarks.board_scenarios import (
    SCENARIO_NAMES,
    load_scenarios,
    validate_scenario,
)
from benchmarks.benchmark_minimax import (
    ROOT,
    deterministic_seed,
    digest_file,
    git_metadata,
    positive_int,
    source_hashes,
    timestamp,
)
from benchmarks.profile_minimax import checked_search


def percentage(numerator, denominator):
    if denominator == 0:
        return "N/A"
    return f"{numerator / denominator:.2%}"


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scenario", choices=SCENARIO_NAMES, default="empty"
    )
    parser.add_argument("--depth", type=positive_int, default=3)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "benchmarks" / "results" / "diagnostics",
    )
    args = parser.parse_args()
    args.output_dir = args.output_dir.expanduser().resolve()
    return args


def build_report(args, scenario, move, stats, diagnostics, hashes, git_info):
    output = io.StringIO()

    print("GoMind Stage 3.4.3.2b - Search Diagnostics", file=output)
    print(f"Generated at: {timestamp()}", file=output)
    print(f"Scenario: {scenario.name}", file=output)
    print(f"Depth: {args.depth}", file=output)
    print(f"Current player: {scenario.current_player.name}", file=output)
    print(f"Base seed: {args.seed}", file=output)
    print(
        f"Effective seed: {deterministic_seed(args.seed, 'measured', 1)}",
        file=output,
    )
    print("Seed policy: existing benchmark, measured index 1.", file=output)
    print("Searches: 1; warm-up: 0; cProfile: disabled.", file=output)
    print(f"Selected result: {move!r}", file=output)
    print(f"Python: {sys.version}", file=output)
    print(f"Platform: {platform.platform()}", file=output)

    print("\nSource SHA-256:", file=output)
    for name, digest in hashes.items():
        print(f"  {name}: {digest}", file=output)

    print("\nGit information:", file=output)
    print(pformat(git_info), file=output)

    print("\nSearchStats:", file=output)
    print(pformat(asdict(stats)), file=output)
    print(
        "elapsed_ms is diagnostic-instrumented latency, "
        "not official benchmark latency.",
        file=output,
    )

    root = asdict(diagnostics.root)
    internal = asdict(diagnostics.internal)
    combined = {
        name: root[name] + internal[name] for name in root
    }

    for name, funnel in (
        ("Root", root),
        ("Internal", internal),
        ("Combined", combined),
    ):
        print(f"\n=== {name} candidate funnel ===", file=output)
        for metric, value in funnel.items():
            print(f"{metric}: {value}", file=output)

        scored = funnel["scored_candidates"]
        selected = funnel["selected_candidates"]
        excluded = funnel["excluded_by_limit"]
        skipped = funnel["skipped_by_cutoff"]
        unexplored = scored - funnel["explored_candidates"]

        print(
            f"excluded_by_limit/scored_candidates: "
            f"{percentage(excluded, scored)} ({excluded}/{scored})",
            file=output,
        )
        print(
            f"skipped_by_cutoff/selected_candidates: "
            f"{percentage(skipped, selected)} ({skipped}/{selected})",
            file=output,
        )
        print(
            f"scored_but_unexplored/scored_candidates: "
            f"{percentage(unexplored, scored)} ({unexplored}/{scored})",
            file=output,
        )

    combined_histogram = (
        Counter(diagnostics.max_cutoff_positions)
        + Counter(diagnostics.min_cutoff_positions)
    )

    for name, histogram, skipped in (
        (
            "MAX",
            diagnostics.max_cutoff_positions,
            diagnostics.max_skipped_by_cutoff,
        ),
        (
            "MIN",
            diagnostics.min_cutoff_positions,
            diagnostics.min_skipped_by_cutoff,
        ),
        (
            "Combined",
            combined_histogram,
            internal["skipped_by_cutoff"],
        ),
    ):
        events = sum(histogram.values())
        average_position = (
            f"{sum(position * count for position, count in histogram.items()) / events:.3f}"
            if events else "N/A"
        )
        average_skipped = (
            f"{skipped / events:.3f}" if events else "N/A"
        )

        print(f"\n=== {name} cutoffs ===", file=output)
        print(f"events: {events}", file=output)
        print(
            f"position_histogram_1_based: {dict(sorted(histogram.items()))}",
            file=output,
        )
        print(f"average_cutoff_position: {average_position}", file=output)
        print(f"selected_candidates_skipped: {skipped}", file=output)
        print(f"average_skipped_per_cutoff: {average_skipped}", file=output)

    print("\n=== Tactical scoring group traversals ===", file=output)
    for name in (
        "parent_group_traversals",
        "child_group_traversals",
        "unique_parent_groups",
        "repeated_parent_group_traversals",
    ):
        print(f"{name}: {getattr(diagnostics, name)}", file=output)

    print(
        "potential_reuse_rate "
        "(repeated_parent_group_traversals/parent_group_traversals): "
        f"{percentage(diagnostics.repeated_parent_group_traversals, diagnostics.parent_group_traversals)}",
        file=output,
    )
    print(
        "Group scope: cache-miss traversals inside tactical scoring "
        "during preparation only. Existing per-candidate cache hits, "
        "pool generation, simulation and evaluation traversals are excluded.",
        file=output,
    )
    print(
        "unique_parent_groups is summed independently per preparation. "
        "No traversal was skipped or reused by diagnostics.",
        file=output,
    )

    print("\nAccounting validation: PASS", file=output)
    print("Result and input-state validation: PASS", file=output)
    print(
        "A high reuse rate is an opportunity estimate, not a speedup estimate.",
        file=output,
    )
    return output.getvalue()


def execute(args):
    args.output_dir.mkdir(parents=True, exist_ok=True)
    output_path = args.output_dir / f"{args.scenario}_d{args.depth}.txt"

    if output_path.exists() or output_path.is_symlink():
        raise FileExistsError(
            f"Report exists: {output_path}. Choose another --output-dir."
        )

    scenario = next(
        item for item in load_scenarios() if item.name == args.scenario
    )
    legal_moves = tuple(validate_scenario(scenario))
    bot = HeuristicMinimaxBot(
        scenario.current_player,
        board_size=scenario.board.size,
        depth=args.depth,
        enable_diagnostics=True,
    )

    hashes = source_hashes()
    for name in (
        "benchmarks/profile_minimax.py",
        "benchmarks/diagnose_minimax.py",
    ):
        hashes[name] = digest_file(ROOT / name)
    git_info = git_metadata()

    move, stats = checked_search(
        bot,
        scenario,
        legal_moves,
        deterministic_seed(args.seed, "measured", 1),
    )
    diagnostics = bot.get_search_diagnostics()
    if diagnostics is None:
        raise RuntimeError("Diagnostics were not enabled.")

    diagnostics.validate(stats)

    current_hashes = source_hashes()
    for name in (
        "benchmarks/profile_minimax.py",
        "benchmarks/diagnose_minimax.py",
    ):
        current_hashes[name] = digest_file(ROOT / name)
    if current_hashes != hashes:
        raise RuntimeError("Source files changed during the diagnostic search.")

    report = build_report(
        args, scenario, move, stats, diagnostics, hashes, git_info
    )
    with output_path.open("x", encoding="utf-8") as handle:
        handle.write(report)

    print(report)
    print(f"Diagnostic report: {output_path}")


def main():
    args = parse_args()
    saved_random_state = random.getstate()

    try:
        execute(args)
    except KeyboardInterrupt:
        print("\nDiagnostic search interrupted.", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"\nDiagnostics failed: {exc}", file=sys.stderr)
        return 1
    finally:
        random.setstate(saved_random_state)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())