"""Search instrumentation tests"""

import itertools
import pytest
import bots.minimax_bot as minimax_module
from bots.minimax_bot import (
    HeuristicMinimaxBot,
    SearchStats,
    TacticalMoveScore,
)
from core.board import Board, Player


class TreeBoard:
    """Minimal deterministic board double for search-tree tests."""

    def __init__(self, name, children=None, score=0.0):
        self.name = name
        self.children = {} if children is None else children
        self.score = score

    def simulate_move(self, player, x, y, previous_board=None):
        return self.children.get((x, y)), []


@pytest.fixture
def fake_clock(monkeypatch):
    """Make every completed select_move call take exactly 125 ms."""
    ticks = itertools.count(start=10.0, step=0.125)
    monkeypatch.setattr(
        minimax_module.time,
        "perf_counter",
        lambda: next(ticks),
    )


def install_tree(monkeypatch, bot):
    """Keep real preparation and minimax for deterministic tree tests."""
    evaluated = []

    def coordinates(board, player):
        return list(board.children)

    def tactical_result(
        board, player, move, child, captured, *, parent_group_cache=None
    ):
        return TacticalMoveScore()

    def evaluate(board, max_player):
        evaluated.append(board.name)
        return board.score

    monkeypatch.setattr(
        bot, "_internal_candidate_coordinates", coordinates
    )
    monkeypatch.setattr(
        bot, "_score_tactical_result", tactical_result
    )
    monkeypatch.setattr(bot, "_evaluate", evaluate)
    return evaluated


def assert_counts(bot, nodes, leaves, cutoffs):
    stats = bot.get_search_stats()
    assert stats.nodes_visited == nodes
    assert stats.leaf_nodes_evaluated == leaves
    assert stats.cutoffs == cutoffs


def test_statistics_are_initialized_per_instance():
    first = HeuristicMinimaxBot(Player.BLACK)
    second = HeuristicMinimaxBot(Player.WHITE, depth=3)

    assert first.get_search_stats() == SearchStats(depth=2)
    assert second.get_search_stats() == SearchStats(depth=3)
    assert first._search_stats is not second._search_stats


def test_depth_is_recorded_at_each_search(fake_clock):
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5, depth=3)
    bot.depth = 4

    assert bot.select_move(Board(5), []) is None

    assert bot.get_search_stats() == SearchStats(
        depth=4,
        elapsed_ms=125.0,
    )


@pytest.mark.parametrize(
    "depth,children",
    [
        (1, {(1, 0): TreeBoard("unvisited")}),
        (2, {}),
        (2, {(1, 0): None}),
    ],
    ids=["depth-limit", "no-candidates", "no-valid-children"],
)
def test_all_terminal_evaluation_paths(
    monkeypatch, fake_clock, depth, children
):
    terminal = TreeBoard("terminal", children=children, score=3.0)
    root = TreeBoard("root", {(0, 0): terminal})
    bot = HeuristicMinimaxBot(Player.BLACK, depth=depth)
    evaluated = install_tree(monkeypatch, bot)

    assert bot.select_move(root, [(0, 0)]) == (0, 0)

    assert evaluated == ["terminal"]
    assert_counts(bot, nodes=1, leaves=1, cutoffs=0)
    assert bot.get_search_stats().depth == depth
    assert bot.get_search_stats().elapsed_ms == pytest.approx(125.0)


def test_invalid_root_candidates_are_not_nodes(monkeypatch, fake_clock):
    leaf = TreeBoard("leaf", score=2.0)
    root = TreeBoard("root", {(0, 0): None, (1, 0): leaf})
    bot = HeuristicMinimaxBot(Player.BLACK, depth=1)
    evaluated = install_tree(monkeypatch, bot)

    assert bot.select_move(root, [(0, 0), (1, 0)]) == (1, 0)

    assert evaluated == ["leaf"]
    assert_counts(bot, nodes=1, leaves=1, cutoffs=0)


def test_real_candidate_simulations_are_not_search_nodes(monkeypatch):
    board = Board(5)
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5, depth=2)
    simulations = []
    evaluations = []
    original_simulate = Board.simulate_move
    original_evaluate = bot._evaluate

    def tracked_simulate(
        self, player, x, y, previous_board=None
    ):
        simulations.append((player, x, y))
        return original_simulate(self, player, x, y, previous_board)

    def tracked_evaluate(current_board, max_player):
        evaluations.append(current_board)
        return original_evaluate(current_board, max_player)

    monkeypatch.setattr(Board, "simulate_move", tracked_simulate)
    monkeypatch.setattr(bot, "_evaluate", tracked_evaluate)

    assert bot.select_move(board, [(0, 0)]) == (0, 0)

    assert_counts(bot, nodes=16, leaves=15, cutoffs=0)
    assert len(evaluations) == 15
    assert len(simulations) > bot.get_search_stats().nodes_visited
    assert bot.get_search_stats().elapsed_ms >= 0.0
    assert board.grid == [[0] * 5 for _ in range(5)]


def test_maximizing_cutoff_in_recursive_tree(monkeypatch, fake_clock):
    b = TreeBoard(
        "B",
        {
            (0, 0): TreeBoard("B1", score=5.0),
            (1, 0): TreeBoard("B2", score=6.0),
        },
    )
    c = TreeBoard(
        "C",
        {
            (0, 0): TreeBoard("C1", score=7.0),
            (1, 0): TreeBoard("C2", score=100.0),
        },
    )
    a = TreeBoard("A", {(0, 0): b, (1, 0): c})
    root = TreeBoard("root", {(0, 0): a})
    bot = HeuristicMinimaxBot(Player.BLACK, depth=3)
    evaluated = install_tree(monkeypatch, bot)

    assert bot.select_move(root, [(0, 0)]) == (0, 0)

    assert evaluated == ["B1", "B2", "C1"]
    assert_counts(bot, nodes=6, leaves=3, cutoffs=1)


def test_minimizing_cutoff_in_recursive_tree(monkeypatch, fake_clock):
    c = TreeBoard(
        "C",
        {
            (0, 0): TreeBoard("C1", score=5.0),
            (1, 0): TreeBoard("C2", score=6.0),
        },
    )
    d = TreeBoard(
        "D",
        {
            (0, 0): TreeBoard("D1", score=4.0),
            (1, 0): TreeBoard("D2", score=-100.0),
        },
    )
    b = TreeBoard("B", {(0, 0): c, (1, 0): d})
    a = TreeBoard("A", {(0, 0): b})
    root = TreeBoard("root", {(0, 0): a})
    bot = HeuristicMinimaxBot(Player.BLACK, depth=4)
    evaluated = install_tree(monkeypatch, bot)

    assert bot.select_move(root, [(0, 0)]) == (0, 0)

    assert evaluated == ["C1", "C2", "D1"]
    assert_counts(bot, nodes=7, leaves=3, cutoffs=1)


def test_statistics_reset_between_searches(monkeypatch, fake_clock):
    b = TreeBoard(
        "B",
        {
            (0, 0): TreeBoard("B1", score=5.0),
            (1, 0): TreeBoard("B2", score=6.0),
        },
    )
    c = TreeBoard(
        "C",
        {
            (0, 0): TreeBoard("C1", score=7.0),
            (1, 0): TreeBoard("C2", score=100.0),
        },
    )
    a = TreeBoard("A", {(0, 0): b, (1, 0): c})
    root = TreeBoard("root", {(0, 0): a})
    bot = HeuristicMinimaxBot(Player.BLACK, depth=3)
    install_tree(monkeypatch, bot)

    assert bot.select_move(root, [(0, 0)]) == (0, 0)
    first = bot.get_search_stats()
    assert_counts(bot, nodes=6, leaves=3, cutoffs=1)

    assert bot.select_move(root, [(0, 0)]) == (0, 0)
    assert bot.get_search_stats() == first

    assert bot.select_move(root, []) is None
    assert bot.get_search_stats() == SearchStats(
        depth=3,
        elapsed_ms=125.0,
    )
    assert first.nodes_visited == 6
    assert first.cutoffs == 1


def test_no_legal_moves_records_statistics(fake_clock):
    board = Board(5)
    for y in range(5):
        for x in range(5):
            board.set(x, y, Player.BLACK.value)

    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)

    assert bot.select_move(board, []) is None

    assert bot.get_search_stats() == SearchStats(
        depth=2,
        elapsed_ms=125.0,
    )


def test_no_valid_best_moves_records_statistics(fake_clock):
    board = Board(5)
    board.set(2, 2, Player.BLACK.value)
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)

    assert bot.select_move(board, [(2, 2)]) is None

    assert bot.get_search_stats() == SearchStats(
        depth=2,
        elapsed_ms=125.0,
    )


def test_resign_records_statistics(monkeypatch, fake_clock):
    leaf = TreeBoard("losing", score=-31.0)
    root = TreeBoard("root", {(0, 0): leaf})
    bot = HeuristicMinimaxBot(Player.BLACK, depth=1)
    evaluated = install_tree(monkeypatch, bot)

    assert bot.select_move(root, [(0, 0)]) == "RESIGN"

    assert evaluated == ["losing"]
    assert bot.get_search_stats() == SearchStats(
        depth=1,
        nodes_visited=1,
        leaf_nodes_evaluated=1,
        elapsed_ms=125.0,
    )


def test_snapshot_cannot_modify_internal_statistics(fake_clock):
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5, depth=1)
    other = HeuristicMinimaxBot(Player.WHITE, board_size=5, depth=1)

    assert bot.select_move(Board(5), [(0, 0)]) == (0, 0)
    expected = bot.get_search_stats()
    snapshot = bot.get_search_stats()

    snapshot.depth = 99
    snapshot.nodes_visited = 99
    snapshot.leaf_nodes_evaluated = 99
    snapshot.cutoffs = 99
    snapshot.elapsed_ms = -1.0

    assert bot.get_search_stats() == expected
    assert bot.get_search_stats() is not expected
    assert other.get_search_stats() == SearchStats(depth=1)


def test_timing_includes_final_random_choice(monkeypatch):
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5, depth=1)
    clock = {"now": 20.0}
    choices = []

    monkeypatch.setattr(
        minimax_module.time,
        "perf_counter",
        lambda: clock["now"],
    )

    def controlled_choice(moves):
        choices.append(list(moves))
        clock["now"] += 0.25
        return moves[-1]

    monkeypatch.setattr(
        minimax_module.random,
        "choice",
        controlled_choice,
    )
    monkeypatch.setattr(bot, "_evaluate", lambda *args: 0.0)

    assert bot.select_move(
        Board(5), [(0, 0), (1, 0)]
    ) == (0, 0)

    assert choices == [[(1, 0), (0, 0)]]
    assert_counts(bot, nodes=2, leaves=2, cutoffs=0)
    assert bot.get_search_stats().elapsed_ms == pytest.approx(250.0)


def test_exception_records_time_and_still_propagates(
    monkeypatch, fake_clock
):
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5, depth=1)

    def fail_evaluation(board, max_player):
        raise RuntimeError("evaluation failed")

    monkeypatch.setattr(bot, "_evaluate", fail_evaluation)

    with pytest.raises(RuntimeError, match="evaluation failed"):
        bot.select_move(Board(5), [(0, 0)])

    assert_counts(bot, nodes=1, leaves=1, cutoffs=0)
    assert bot.get_search_stats().elapsed_ms == pytest.approx(125.0)