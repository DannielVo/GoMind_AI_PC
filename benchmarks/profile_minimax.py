"""Profile one Minimax search without changing production behavior."""

from __future__ import annotations

import argparse
import cProfile
import io
import json
import math
import platform
import pstats
import random
import sys

from dataclasses import asdict
from pathlib import Path

from bots.minimax_bot import HeuristicMinimaxBot
from core.board import Board
from benchmarks.board_scenarios import (
    SCENARIO_NAMES,
    load_scenarios,
    validate_scenario,
)
from benchmarks.benchmark_minimax import (
    ROOT,
    board_signature,
    deterministic_seed,
    digest_file,
    git_metadata,
    nonnegative_int,
    positive_int,
    source_hashes,
    timestamp,
)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scenario", choices=SCENARIO_NAMES, default="empty"
    )
    parser.add_argument("--depth", type=positive_int, default=3)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--warmup", type=nonnegative_int, default=1)
    parser.add_argument("--top", type=positive_int, default=20)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "benchmarks" / "results" / "profiling",
    )
    args = parser.parse_args()
    args.output_dir = args.output_dir.expanduser().resolve()
    return args


def checked_search(bot, scenario, legal_moves, seed, profiler=None):
    """Prepare and validate outside the optionally profiled search."""
    original = (
        board_signature(scenario.board),
        board_signature(scenario.previous_board),
    )
    board = scenario.board.copy()
    previous = (
        None
        if scenario.previous_board is None
        else scenario.previous_board.copy()
    )
    moves = list(legal_moves)
    inputs = (board_signature(board), board_signature(previous))

    random.seed(seed)

    if profiler is None:
        move = bot.select_move(
            board, moves, previous_board=previous
        )
    else:
        move = profiler.runcall(
            bot.select_move,
            board,
            moves,
            previous_board=previous,
        )

    stats = bot.get_search_stats()

    if original != (
        board_signature(scenario.board),
        board_signature(scenario.previous_board),
    ):
        raise RuntimeError("Original scenario board or history was mutated.")

    if inputs != (
        board_signature(board),
        board_signature(previous),
    ):
        raise RuntimeError("Search input board or history was mutated.")

    if moves != list(legal_moves):
        raise RuntimeError("Search mutated the legal root move list.")

    if type(stats.depth) is not int or stats.depth != bot.depth:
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
        raise ValueError("Playable scenario produced no visited nodes.")

    if (
        isinstance(stats.elapsed_ms, bool)
        or not isinstance(stats.elapsed_ms, (int, float))
        or not math.isfinite(stats.elapsed_ms)
        or stats.elapsed_ms < 0
    ):
        raise ValueError(f"Invalid elapsed time: {stats.elapsed_ms!r}")

    if move is None:
        if legal_moves:
            raise ValueError("Unexpected PASS with legal root moves.")
    elif isinstance(move, str) and move == "RESIGN":
        pass
    elif (
        isinstance(move, tuple)
        and len(move) == 2
        and all(type(value) is int for value in move)
        and move in legal_moves
    ):
        pass
    else:
        raise ValueError(f"Invalid selected move or action: {move!r}")

    return move, stats


def build_report(args, scenario, move, search_stats, profiler, hashes, git_info):
    output = io.StringIO()

    print("GoMind Stage 3.4.3.2a - Function-level Profiling", file=output)
    print(f"Generated at: {timestamp()}", file=output)
    print(f"Scenario: {scenario.name}", file=output)
    print(f"Description: {scenario.description}", file=output)
    print(f"Board size: {scenario.board.size}", file=output)
    print(f"Current player: {scenario.current_player.name}", file=output)
    print(f"Search depth: {args.depth}", file=output)
    print(f"Base seed: {args.seed}", file=output)
    print(
        "Profiled-run seed: "
        f"{deterministic_seed(args.seed, 'measured', 1)}",
        file=output,
    )
    print(
        "Seed policy: existing benchmark deterministic_seed; "
        "warmup indices start at 1; profiled run uses measured index 1.",
        file=output,
    )
    print(f"Unprofiled warm-up searches: {args.warmup}", file=output)
    print("Profiled searches: 1", file=output)
    print(f"Selected result: {move!r}", file=output)
    print(f"Python: {sys.version}", file=output)
    print(f"Platform: {platform.platform()}", file=output)
    print(f"Python executable: {sys.executable}", file=output)

    print("\nSource SHA-256:", file=output)
    for name, digest in hashes.items():
        print(f"  {name}: {digest}", file=output)

    print("\nGit information:", file=output)
    print(
        json.dumps(git_info, indent=2, ensure_ascii=False),
        file=output,
    )

    print("\nSearchStats:", file=output)
    print(json.dumps(asdict(search_stats), indent=2), file=output)
    print(
        "\nSearchStats.elapsed_ms is PROFILER-INSTRUMENTED latency. "
        "Do not compare it directly with normal benchmark latency.",
        file=output,
    )
    print(
        "Only select_move was profiled. Setup, warm-up, validation, "
        "reporting and export were excluded.",
        file=output,
    )
    print(
        "Timing columns below use seconds. Cumulative times overlap; "
        "do not add nested cumulative times.",
        file=output,
    )

    stats = pstats.Stats(profiler, stream=output)

    print("\n=== Top functions by cumulative time ===", file=output)
    stats.sort_stats(pstats.SortKey.CUMULATIVE).print_stats(args.top)

    print("\n=== Top functions by exclusive time ===", file=output)
    stats.sort_stats(pstats.SortKey.TIME).print_stats(args.top)

    print("\n=== Target functions, including functions outside the top list ===", file=output)
    print(
        "total_calls | primitive_calls | tottime_s | cumtime_s | "
        "file:line(function)",
        file=output,
    )

    targets = (
        (HeuristicMinimaxBot, "select_move"),
        (HeuristicMinimaxBot, "_minimax"),
        (HeuristicMinimaxBot, "_prepare_ordered_moves"),
        (HeuristicMinimaxBot, "_internal_candidate_coordinates"),
        (HeuristicMinimaxBot, "_generate_ordered_moves"),
        (HeuristicMinimaxBot, "_score_tactical_result"),
        (Board, "simulate_move"),
        (Board, "copy"),
        (Board, "place_stone"),
        (Board, "_group_and_liberties"),
        (HeuristicMinimaxBot, "_group_liberty_and_group"),
        (HeuristicMinimaxBot, "_evaluate"),
    )

    for owner, name in targets:
        function = getattr(owner, name, None)
        if function is None:
            print(
                f"MISSING_FROM_SOURCE: {owner.__name__}.{name}",
                file=output,
            )
            continue

        code = function.__code__
        key = (code.co_filename, code.co_firstlineno, code.co_name)
        entry = stats.stats.get(key)
        location = f"{key[0]}:{key[1]}({key[2]})"

        if entry is None:
            print(f"PRESENT_NOT_CALLED: {location}", file=output)
            continue

        primitive, total, exclusive, cumulative, _ = entry
        print(
            f"{total:11d} | {primitive:15d} | "
            f"{exclusive:9.6f} | {cumulative:9.6f} | {location}",
            file=output,
        )

    group_and_simulation = (
        r"\((simulate_move|copy|place_stone|"
        r"_group_and_liberties|_group_liberty_and_group)\)"
    )

    print("\n=== Callers of simulation and group functions ===", file=output)
    stats.sort_stats(pstats.SortKey.CUMULATIVE).print_callers(
        group_and_simulation
    )

    print("\n=== Callees of simulation and group functions ===", file=output)
    stats.print_callees(group_and_simulation)

    print(
        "\nNot collected: candidate funnel, top-15 exclusions, "
        "prepared-but-unexplored candidates, cutoff ordinals, "
        "repeated parent-group identities, exact root/internal "
        "preparation timings, or tactical rank versus exact values.",
        file=output,
    )

    return output.getvalue()


def execute(args):
    stem = f"{args.scenario}_d{args.depth}"
    args.output_dir.mkdir(parents=True, exist_ok=True)
    profile_path = args.output_dir / f"{stem}.prof"
    report_path = args.output_dir / f"{stem}.txt"

    for path in (profile_path, report_path):
        if path.exists() or path.is_symlink():
            raise FileExistsError(
                f"Output already exists: {path}. "
                "Choose a different --output-dir."
            )

    scenario = next(
        item
        for item in load_scenarios()
        if item.name == args.scenario
    )
    legal_moves = tuple(validate_scenario(scenario))
    bot = HeuristicMinimaxBot(
        color=scenario.current_player,
        board_size=scenario.board.size,
        depth=args.depth,
    )

    hashes = source_hashes()
    hashes["benchmarks/profile_minimax.py"] = digest_file(
        Path(__file__).resolve()
    )
    git_info = git_metadata()

    for index in range(1, args.warmup + 1):
        print(f"Unprofiled warm-up {index}/{args.warmup}", flush=True)
        checked_search(
            bot,
            scenario,
            legal_moves,
            deterministic_seed(args.seed, "warmup", index),
        )

    print(
        f"Profiling one search: {args.scenario}, depth={args.depth}",
        flush=True,
    )
    profiler = cProfile.Profile()
    move, search_stats = checked_search(
        bot,
        scenario,
        legal_moves,
        deterministic_seed(args.seed, "measured", 1),
        profiler=profiler,
    )

    current_hashes = source_hashes()
    current_hashes["benchmarks/profile_minimax.py"] = digest_file(
        Path(__file__).resolve()
    )
    if current_hashes != hashes:
        raise RuntimeError("Source files changed during profiling.")

    report = build_report(
        args, scenario, move, search_stats, profiler, hashes, git_info
    )

    with report_path.open("x", encoding="utf-8") as handle:
        if profile_path.exists() or profile_path.is_symlink():
            raise FileExistsError(f"Output already exists: {profile_path}")
        profiler.dump_stats(str(profile_path))
        handle.write(report)

    print(report)
    print(f"Raw profile: {profile_path}")
    print(f"Text report: {report_path}")


def main():
    args = parse_args()
    saved_random_state = random.getstate()

    try:
        execute(args)
    except KeyboardInterrupt:
        print("\nProfiling interrupted.", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"\nProfiling failed: {exc}", file=sys.stderr)
        return 1
    finally:
        random.setstate(saved_random_state)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())