"""Stage 3.2 development baseline using existing SearchStats."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import platform
import random
import statistics
import subprocess
import sys
import tempfile

from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bots.minimax_bot import HeuristicMinimaxBot
from benchmarks.board_scenarios import (
    SCENARIO_NAMES,
    load_scenarios,
    scenario_definition,
    validate_scenario,
)


ROOT = Path(__file__).resolve().parents[1]
LOCAL_TIMEZONE = timezone(timedelta(hours=7))
OUTPUT_NAMES = (
    "baseline_minimax.csv",
    "baseline_minimax_raw.csv",
    "baseline_metadata.json",
)
SOURCE_NAMES = (
    "bots/minimax_bot.py",
    "core/board.py",
    "core/game.py",
    "benchmarks/__init__.py",
    "benchmarks/board_scenarios.py",
    "benchmarks/benchmark_minimax.py",
)


@dataclass
class RunResult:
    scenario: str
    board_size: int
    current_player: str
    depth: int
    run_index: int
    random_seed: int
    legal_root_moves: int
    selected_move: str
    nodes_visited: int
    leaf_nodes_evaluated: int
    cutoffs: int
    elapsed_ms: float


def timestamp() -> str:
    return datetime.now(LOCAL_TIMEZONE).isoformat(timespec="seconds")


def digest_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_hashes() -> dict[str, str]:
    return {name: digest_file(ROOT / name) for name in SOURCE_NAMES}


def deterministic_seed(base: int, phase: str, index: int) -> int:
    """Use the same phase/index seed for every scenario and depth."""
    payload = f"gomind-stage3.2-v1|{base}|{phase}|{index}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(payload).digest()[:8], "big")


def board_signature(board):
    if board is None:
        return None
    return board.size, tuple(tuple(row) for row in board.grid)


def positive_int(value: str) -> int:
    result = int(value)
    if result <= 0:
        raise argparse.ArgumentTypeError("Must be a positive integer.")
    return result


def nonnegative_int(value: str) -> int:
    result = int(value)
    if result < 0:
        raise argparse.ArgumentTypeError("Must be a non-negative integer.")
    return result


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--depths", nargs="+", type=positive_int, default=[2, 3]
    )
    parser.add_argument("--runs", type=positive_int, default=10)
    parser.add_argument("--warmup", type=nonnegative_int, default=2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--scenarios", nargs="+", choices=SCENARIO_NAMES,
        default=list(SCENARIO_NAMES),
    )
    parser.add_argument(
        "--output-dir", type=Path,
        default=ROOT / "benchmarks" / "results",
    )
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()

    args.depths = sorted(set(args.depths))
    selected = set(args.scenarios)
    args.scenarios = [
        name for name in SCENARIO_NAMES if name in selected
    ]
    args.output_dir = args.output_dir.expanduser().resolve()
    return args


def check_targets(output: Path, overwrite: bool) -> None:
    for name in OUTPUT_NAMES:
        target = output / name
        if target.is_symlink():
            raise ValueError(f"Refusing a symbolic-link output: {target}")
        if target.exists():
            if not target.is_file():
                raise ValueError(f"Output is not a regular file: {target}")
            if not overwrite:
                raise FileExistsError(
                    f"Baseline exists: {target}. "
                    "Choose another --output-dir or use --overwrite."
                )


@contextmanager
def output_session(output: Path, overwrite: bool):
    """Validate writability and reserve the destination before searching."""
    output.mkdir(parents=True, exist_ok=True)
    check_targets(output, overwrite)
    lock = output / ".benchmark.lock"

    try:
        handle = lock.open("x", encoding="utf-8")
    except FileExistsError as exc:
        raise RuntimeError(
            f"Output is locked: {lock}. If a previous process crashed, "
            "verify no runner is active before manually removing the lock."
        ) from exc

    try:
        with handle:
            handle.write(f"pid={os.getpid()}\nstarted={timestamp()}\n")

        with tempfile.TemporaryDirectory(
            prefix=".benchmark-stage-", dir=output
        ) as temporary:
            yield Path(temporary)
    finally:
        lock.unlink(missing_ok=True)


def run_search(
    bot, scenario, legal_moves, depth, phase, index, base_seed
) -> RunResult:
    board = scenario.board.copy()
    previous = (
        None
        if scenario.previous_board is None
        else scenario.previous_board.copy()
    )
    root_moves = list(legal_moves)

    original_signature = (
        board_signature(scenario.board),
        board_signature(scenario.previous_board),
    )
    input_signature = (
        board_signature(board),
        board_signature(previous),
    )
    seed = deterministic_seed(base_seed, phase, index)
    random.seed(seed)

    try:
        move = bot.select_move(
            board,
            root_moves,
            previous_board=previous,
        )
        stats = bot.get_search_stats()
    except Exception as exc:
        raise RuntimeError(
            f"{scenario.name}, depth={depth}, {phase}={index}: "
            f"{type(exc).__name__}: {exc}"
        ) from exc

    if original_signature != (
        board_signature(scenario.board),
        board_signature(scenario.previous_board),
    ):
        raise RuntimeError("Original scenario board or history was mutated.")

    if input_signature != (
        board_signature(board),
        board_signature(previous),
    ):
        raise RuntimeError("Search mutated its input board or history.")

    if root_moves != list(legal_moves):
        raise RuntimeError("Search mutated its legal root move list.")

    if type(stats.depth) is not int or stats.depth != depth:
        raise ValueError("Recorded search depth does not match configuration.")

    counters = (
        stats.nodes_visited,
        stats.leaf_nodes_evaluated,
        stats.cutoffs,
    )
    if any(type(value) is not int or value < 0 for value in counters):
        raise ValueError(f"Invalid search counters: {counters}")

    if stats.leaf_nodes_evaluated > stats.nodes_visited:
        raise ValueError("Leaf count exceeds visited nodes.")

    if stats.cutoffs > stats.nodes_visited:
        raise ValueError("Cutoff count exceeds visited nodes.")

    if legal_moves and stats.nodes_visited == 0:
        raise ValueError("A playable scenario produced no visited nodes.")

    if (
        isinstance(stats.elapsed_ms, bool)
        or not isinstance(stats.elapsed_ms, (int, float))
        or not math.isfinite(stats.elapsed_ms)
        or stats.elapsed_ms < 0
    ):
        raise ValueError(f"Invalid elapsed time: {stats.elapsed_ms!r}")

    if move is None:
        action = "PASS"
        if legal_moves:
            raise ValueError(
                f"{scenario.name}: unexpected PASS with legal root moves."
            )
    elif isinstance(move, str) and move == "RESIGN":
        action = "RESIGN"
        print(
            f"  NOTICE: {phase} {index} returned RESIGN.",
            flush=True,
        )
    elif (
        isinstance(move, tuple)
        and len(move) == 2
        and all(type(value) is int for value in move)
        and move in legal_moves
    ):
        action = f"{move[0]},{move[1]}"
    else:
        raise ValueError(
            f"{scenario.name}: invalid selected move or action: {move!r}"
        )

    return RunResult(
        scenario=scenario.name,
        board_size=scenario.board.size,
        current_player=scenario.current_player.name,
        depth=stats.depth,
        run_index=index,
        random_seed=seed,
        legal_root_moves=len(legal_moves),
        selected_move=action,
        nodes_visited=stats.nodes_visited,
        leaf_nodes_evaluated=stats.leaf_nodes_evaluated,
        cutoffs=stats.cutoffs,
        elapsed_ms=stats.elapsed_ms,
    )


def aggregate(rows: list[RunResult], warmup: int) -> dict:
    first = rows[0]
    latencies = [row.elapsed_ms for row in rows]
    counter_values = {
        (
            row.nodes_visited,
            row.leaf_nodes_evaluated,
            row.cutoffs,
        )
        for row in rows
    }
    consistent = len(counter_values) == 1

    if not consistent:
        print(
            f"WARNING: varying counters for {first.scenario}, "
            f"depth={first.depth}: {sorted(counter_values)}",
            flush=True,
        )

    return {
        "scenario": first.scenario,
        "board_size": first.board_size,
        "current_player": first.current_player,
        "depth": first.depth,
        "legal_root_moves": first.legal_root_moves,
        "measured_runs": len(rows),
        "warmup_runs": warmup,
        "median_latency_ms": statistics.median(latencies),
        "mean_latency_ms": statistics.mean(latencies),
        "min_latency_ms": min(latencies),
        "max_latency_ms": max(latencies),
        "stddev_latency_ms": (
            statistics.stdev(latencies) if len(rows) > 1 else 0.0
        ),
        "median_nodes_visited": statistics.median(
            row.nodes_visited for row in rows
        ),
        "median_leaf_nodes_evaluated": statistics.median(
            row.leaf_nodes_evaluated for row in rows
        ),
        "median_cutoffs": statistics.median(
            row.cutoffs for row in rows
        ),
        "search_counts_consistent": consistent,
    }


def git_metadata() -> dict:
    def read_git(arguments):
        try:
            completed = subprocess.run(
                ["git", "--no-optional-locks", *arguments],
                cwd=ROOT,
                env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None

        if completed.returncode != 0:
            return None
        return completed.stdout.rstrip("\r\n")

    commit = read_git(["rev-parse", "HEAD"])
    status = read_git([
        "status", "--porcelain=v1", "--untracked-files=all"
    ])
    return {
        "commit": commit,
        "working_tree_status": status,
        "working_tree_dirty": None if status is None else bool(status),
        "identity_note": (
            "Commit alone does not identify dirty or untracked source. "
            "See source_sha256 for exact benchmark source contents."
        ),
    }


def write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def print_summary(aggregated: list[dict]) -> None:
    print(
        "\nScenario | Depth | Median (ms) | Mean (ms) | "
        "Nodes | Leaves | Cutoffs | Consistent"
    )
    for row in aggregated:
        print(
            f"{row['scenario']:8} | "
            f"{row['depth']:5} | "
            f"{row['median_latency_ms']:11.3f} | "
            f"{row['mean_latency_ms']:9.3f} | "
            f"{row['median_nodes_visited']:7g} | "
            f"{row['median_leaf_nodes_evaluated']:7g} | "
            f"{row['median_cutoffs']:7g} | "
            f"{row['search_counts_consistent']}"
        )


def publish(stage: Path, output: Path, overwrite: bool) -> None:
    """Publish metadata last; its presence marks a completed export."""
    check_targets(output, overwrite)
    metadata_path = output / OUTPUT_NAMES[2]
    metadata_path.unlink(missing_ok=True)

    for name in (
        "baseline_minimax_raw.csv",
        "baseline_minimax.csv",
        "baseline_metadata.json",
    ):
        os.replace(stage / name, output / name)


def execute(args) -> None:
    started_at = timestamp()
    scenarios = [
        scenario
        for scenario in load_scenarios()
        if scenario.name in args.scenarios
    ]
    prepared = [
        (scenario, tuple(validate_scenario(scenario)))
        for scenario in scenarios
    ]
    definitions = [
        scenario_definition(scenario) for scenario in scenarios
    ]
    fingerprint = hashlib.sha256(
        json.dumps(
            definitions,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    initial_signatures = [
        (
            board_signature(scenario.board),
            board_signature(scenario.previous_board),
        )
        for scenario in scenarios
    ]
    initial_sources = source_hashes()

    configurations = len(scenarios) * len(args.depths)
    warmup_total = configurations * args.warmup
    measured_total = configurations * args.runs

    print(
        f"Stage 3.2 development baseline\n"
        f"Scenarios: {', '.join(args.scenarios)}\n"
        f"Depths: {args.depths}; board: 9x9; base seed: {args.seed}\n"
        f"Warm-up/config: {args.warmup}; measured/config: {args.runs}\n"
        f"Configurations: {configurations}; "
        f"searches: {warmup_total + measured_total}\n"
        f"Output: {args.output_dir}",
        flush=True,
    )

    raw = []
    aggregated = []

    with output_session(args.output_dir, args.overwrite) as stage:
        git_start = git_metadata()

        for scenario, legal_moves in prepared:
            for depth in args.depths:
                print(
                    f"\nScenario={scenario.name}; depth={depth}; "
                    f"legal root moves={len(legal_moves)}",
                    flush=True,
                )
                bot = HeuristicMinimaxBot(
                    color=scenario.current_player,
                    board_size=9,
                    depth=depth,
                )

                for index in range(1, args.warmup + 1):
                    print(
                        f"  Warm-up {index}/{args.warmup}",
                        flush=True,
                    )
                    run_search(
                        bot, scenario, legal_moves, depth,
                        "warmup", index, args.seed,
                    )

                configuration_rows = []
                for index in range(1, args.runs + 1):
                    print(
                        f"  Measured {index}/{args.runs}",
                        flush=True,
                    )
                    row = run_search(
                        bot, scenario, legal_moves, depth,
                        "measured", index, args.seed,
                    )
                    configuration_rows.append(row)
                    raw.append(row)

                aggregated.append(
                    aggregate(configuration_rows, args.warmup)
                )

        if len(raw) != measured_total or len(aggregated) != configurations:
            raise RuntimeError("Incomplete benchmark result counts.")

        for scenario, signature in zip(
            scenarios, initial_signatures, strict=True
        ):
            if signature != (
                board_signature(scenario.board),
                board_signature(scenario.previous_board),
            ):
                raise RuntimeError("Original scenario state changed.")

        if source_hashes() != initial_sources:
            raise RuntimeError("Benchmark source changed during execution.")

        raw_path = stage / "baseline_minimax_raw.csv"
        aggregate_path = stage / "baseline_minimax.csv"

        write_csv(
            raw_path,
            [asdict(row) for row in raw],
            [field.name for field in fields(RunResult)],
        )
        write_csv(
            aggregate_path,
            aggregated,
            list(aggregated[0]),
        )

        variations = [
            {
                "scenario": row["scenario"],
                "depth": row["depth"],
            }
            for row in aggregated
            if not row["search_counts_consistent"]
        ]

        metadata = {
            "status": "complete",
            "benchmark_name": "GoMind Minimax Development Baseline",
            "benchmark_stage": "3.2",
            "benchmark_schema_version": 1,
            "started_at": started_at,
            "completed_at": timestamp(),
            "timestamp_timezone": "Asia/Bangkok, UTC+07:00",
            "board_size": 9,
            "scenario_names": args.scenarios,
            "scenario_definitions": definitions,
            "scenario_fingerprint_sha256": fingerprint,
            "search_depths": args.depths,
            "warmup_runs_per_configuration": args.warmup,
            "measured_runs_per_configuration": args.runs,
            "configuration_count": configurations,
            "warmup_searches": warmup_total,
            "measured_searches": measured_total,
            "total_searches": warmup_total + measured_total,
            "base_random_seed": args.seed,
            "seed_policy": (
                "SHA256 UTF-8 of "
                "'gomind-stage3.2-v1|BASE|PHASE|INDEX'; "
                "first 8 bytes interpreted as unsigned big-endian. "
                "PHASE is warmup or measured; INDEX starts at 1. "
                "Scenario and depth do not change the repetition seed. "
                "random.seed is called outside select_move."
            ),
            "python_version": sys.version,
            "python_implementation": platform.python_implementation(),
            "python_executable": sys.executable,
            "operating_system": platform.platform(),
            "machine": platform.machine(),
            "cpu": (
                platform.processor()
                or os.environ.get("PROCESSOR_IDENTIFIER")
                or None
            ),
            "logical_cpu_count": os.cpu_count(),
            "ram_bytes": None,
            "ram_note": (
                "Unavailable through the selected portable stdlib APIs; "
                "record physical RAM manually when archiving the baseline."
            ),
            "git_at_start": git_start,
            "git_at_end": git_metadata(),
            "source_sha256": initial_sources,
            "internal_candidate_limit": 15,
            "root_candidate_limit": None,
            "root_move_order": "Ascending y, then ascending x.",
            "node_counting_convention": (
                "One visited node per _minimax invocation; "
                "select_move root excluded; invalid candidates and "
                "candidate-generation simulations excluded."
            ),
            "leaf_counting_convention": (
                "One count immediately before each terminal _evaluate call."
            ),
            "cutoff_counting_convention": (
                "Existing beta <= alpha events; not pruned-node counts."
            ),
            "latency_metric": "SearchStats.elapsed_ms",
            "latency_scope": {
                "includes": [
                    "Root candidate simulation",
                    "Internal candidate generation and defensive handling",
                    "Recursive minimax and alpha-beta",
                    "Heuristic evaluation",
                    "Final random move selection",
                    "Search instrumentation overhead",
                ],
                "excludes": [
                    "Root legal move generation",
                    "External board and history copies",
                    "Bot initialization and random seeding",
                    "Pygame and UI",
                    "Applying the selected move",
                    "Benchmark validation, logging and exports",
                ],
            },
            "aggregation": {
                "primary_latency": "median",
                "supplementary_latency": "mean",
                "standard_deviation": (
                    "Sample stdev, n-1 denominator; "
                    "reported as 0.0 when n=1 by convention."
                ),
                "outliers": "All observations retained.",
                "raw_values": "Not rounded before aggregation or export.",
            },
            "implementation_limitations": [
                "Alpha and beta reset independently for every root candidate.",
                "Depth 2 normally has zero cutoffs with finite evaluations.",
                "Depth 3 permits cutoffs but does not guarantee them.",
                "The internal limit of 15 does not limit root branching.",
                "Move generation performs simulations outside node counts.",
                "No Ko-specific scenario is included.",
                "This is not an optimization ablation experiment.",
                "Power mode and background load are not controlled by runner.",
            ],
            "counter_variations": variations,
            "resign_measured_runs": sum(
                row.selected_move == "RESIGN" for row in raw
            ),
            "output_directory": str(args.output_dir),
            "invocation_arguments": sys.argv[1:],
            "files": {
                "baseline_minimax.csv": {
                    "rows": len(aggregated),
                    "sha256": digest_file(aggregate_path),
                },
                "baseline_minimax_raw.csv": {
                    "rows": len(raw),
                    "sha256": digest_file(raw_path),
                },
            },
        }

        with (stage / "baseline_metadata.json").open(
            "w", encoding="utf-8"
        ) as handle:
            json.dump(
                metadata, handle, indent=2,
                ensure_ascii=False, allow_nan=False,
            )
            handle.write("\n")

        publish(stage, args.output_dir, args.overwrite)

    print_summary(aggregated)
    print("\nCompleted baseline files:")
    for name in OUTPUT_NAMES:
        print(args.output_dir / name)

    if variations:
        print(
            "\nWARNING: counter variation was detected. "
            "Review raw rows and metadata before accepting this baseline."
        )


def main() -> int:
    args = parse_args()
    saved_random_state = random.getstate()

    try:
        execute(args)
    except KeyboardInterrupt:
        print(
            "\nBenchmark interrupted; no new completed baseline was published.",
            file=sys.stderr,
        )
        return 130
    except (OSError, ValueError, RuntimeError) as exc:
        print(
            f"\nBenchmark failed: {exc}\n"
            "Do not accept results without complete metadata and "
            "matching CSV checksums.",
            file=sys.stderr,
        )
        return 1
    finally:
        random.setstate(saved_random_state)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())