"""Focused regression tests for optional search diagnostics."""

import random

import pytest

from bots.minimax_bot import (
    CandidateFunnel,
    HeuristicMinimaxBot,
    SearchDiagnostics,
    TacticalMoveScore,
)
from core.board import Board, Player


def test_diagnostics_are_disabled_by_default():
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5, depth=1)

    assert bot.get_search_diagnostics() is None
    assert bot.select_move(Board(5), [(0, 0)]) == (0, 0)
    assert bot.get_search_diagnostics() is None
    assert bot._diagnostic_parent_groups is None


def test_enabled_diagnostics_preserve_behavior_reset_and_isolate():
    previous = Board(5)
    board, _ = previous.simulate_move(Player.BLACK, 2, 2)
    assert board is not None
    original_board = board.copy()
    original_previous = previous.copy()
    moves = [(0, 0), (1, 0)]
    original_moves = moves[:]
    observations = []
    saved_random_state = random.getstate()

    try:
        for enabled in (False, True):
            bot = HeuristicMinimaxBot(
                Player.WHITE,
                board_size=5,
                depth=2,
                enable_diagnostics=enabled,
            )
            random.seed(42)
            move = bot.select_move(board, moves, previous)
            stats = bot.get_search_stats()
            observations.append(
                (
                    move,
                    stats.depth,
                    stats.nodes_visited,
                    stats.leaf_nodes_evaluated,
                    stats.cutoffs,
                    random.getstate(),
                )
            )
    finally:
        random.setstate(saved_random_state)

    assert observations[0] == observations[1]
    assert board.grid == original_board.grid
    assert previous.grid == original_previous.grid
    assert moves == original_moves

    snapshot = bot.get_search_diagnostics()
    snapshot.validate(bot.get_search_stats())
    external = bot.get_search_diagnostics()
    external.root.generated_candidates += 100
    external.max_cutoff_positions[99] = 100
    assert bot.get_search_diagnostics() == snapshot

    stats_before = bot.get_search_stats()
    bot._score_tactical_move(board, Player.WHITE, (0, 0), previous)
    assert bot.get_search_diagnostics() == snapshot
    assert bot.get_search_stats() == stats_before

    other = HeuristicMinimaxBot(
        Player.BLACK, board_size=5, enable_diagnostics=True
    )
    assert other.get_search_diagnostics() == SearchDiagnostics()

    assert bot.select_move(board, [], previous) is None
    assert bot.get_search_diagnostics() == SearchDiagnostics()
    bot.get_search_diagnostics().validate(bot.get_search_stats())
    assert snapshot.root.explored_candidates == 2


def test_funnel_counts_duplicates_illegals_and_limit_exclusions(monkeypatch):
    bot = HeuristicMinimaxBot(
        Player.BLACK, board_size=5, depth=2, enable_diagnostics=True
    )

    def coordinates(board, player):
        legal = [
            (x, y)
            for y in range(5)
            for x in range(5)
            if board.get(x, y) == 0
        ]
        return legal + [legal[0], (0, 0), (-1, 0)]

    monkeypatch.setattr(bot, "_internal_candidate_coordinates", coordinates)

    assert bot.select_move(Board(5), [(0, 0)]) == (0, 0)
    diagnostics = bot.get_search_diagnostics()
    diagnostics.validate(bot.get_search_stats())

    assert diagnostics.root == CandidateFunnel(
        preparation_calls=1,
        generated_candidates=1,
        unique_candidates=1,
        simulated_candidates=1,
        legal_candidates=1,
        scored_candidates=1,
        selected_candidates=1,
        explored_candidates=1,
    )
    assert diagnostics.internal == CandidateFunnel(
        preparation_calls=1,
        generated_candidates=27,
        unique_candidates=26,
        simulated_candidates=26,
        illegal_candidates=2,
        legal_candidates=24,
        scored_candidates=24,
        selected_candidates=15,
        explored_candidates=15,
        excluded_by_limit=9,
    )


class Node:
    def __init__(self, children=(), score=0.0):
        self.children = {
            (index, 0): child for index, child in enumerate(children)
        }
        self.score = score

    def simulate_move(self, player, x, y, previous_board=None):
        return self.children.get((x, y)), []


@pytest.mark.parametrize("maximizing", [True, False])
@pytest.mark.parametrize("final_candidate", [False, True])
def test_cutoff_positions_and_final_candidate_accounting(
    monkeypatch, maximizing, final_candidate
):
    if maximizing:
        first = Node(children=[Node(score=6.0)])
        second = Node(
            children=[
                Node(score=5.0 if final_candidate else 7.0),
                Node(score=7.0),
            ]
        )
        branch = Node(children=[first, second])
        depth = 3
    else:
        first = Node(children=[Node(score=6.0)])
        second = Node(
            children=[
                Node(score=7.0 if final_candidate else 5.0),
                Node(score=5.0),
            ]
        )
        branch = Node(children=[Node(children=[first, second])])
        depth = 4

    root = Node(children=[branch])
    bot = HeuristicMinimaxBot(
        Player.BLACK, depth=depth, enable_diagnostics=True
    )
    monkeypatch.setattr(
        bot,
        "_internal_candidate_coordinates",
        lambda board, player: list(board.children),
    )
    monkeypatch.setattr(
        bot,
        "_score_tactical_result",
        lambda *args: TacticalMoveScore(),
    )
    monkeypatch.setattr(
        bot, "_evaluate", lambda board, player: board.score
    )

    assert bot.select_move(root, [(0, 0)]) == (0, 0)
    diagnostics = bot.get_search_diagnostics()
    stats = bot.get_search_stats()
    diagnostics.validate(stats)

    position = 2 if final_candidate else 1
    skipped = 0 if final_candidate else 1

    assert stats.cutoffs == 1
    assert diagnostics.internal.skipped_by_cutoff == skipped

    if maximizing:
        assert diagnostics.max_cutoff_positions == {position: 1}
        assert diagnostics.min_cutoff_positions == {}
        assert diagnostics.max_skipped_by_cutoff == skipped
    else:
        assert diagnostics.min_cutoff_positions == {position: 1}
        assert diagnostics.max_cutoff_positions == {}
        assert diagnostics.min_skipped_by_cutoff == skipped


def test_parent_group_identity_cache_misses_and_preparation_scope(monkeypatch):
    board = Board(5)
    board.set(1, 1, Player.BLACK.value)
    board.set(2, 1, Player.BLACK.value)
    bot = HeuristicMinimaxBot(
        Player.BLACK, board_size=5, enable_diagnostics=True
    )
    original_group = Board._group_and_liberties
    parent_starts = []

    def tracked_group(self, x, y):
        if self is board:
            parent_starts.append((x, y))
        return original_group(self, x, y)

    monkeypatch.setattr(Board, "_group_and_liberties", tracked_group)

    for _ in range(2):
        bot._prepare_ordered_moves(
            board, Player.BLACK, [(0, 1), (3, 1)]
        )

    diagnostics = bot.get_search_diagnostics()

    assert set(parent_starts) == {(1, 1), (2, 1)}
    assert len(parent_starts) == 4
    assert diagnostics.parent_group_traversals == 4
    assert diagnostics.unique_parent_groups == 2
    assert diagnostics.repeated_parent_group_traversals == 2
    assert diagnostics.child_group_traversals == 4
    assert bot._diagnostic_parent_groups is None


@pytest.mark.parametrize(
    "mode", ["no-root", "illegal-root", "empty-internal"]
)
def test_empty_and_illegal_search_paths(monkeypatch, mode):
    bot = HeuristicMinimaxBot(
        Player.BLACK, board_size=5, depth=2, enable_diagnostics=True
    )
    board = Board(5)

    if mode == "no-root":
        moves = []
    elif mode == "illegal-root":
        moves = [(5, 0), (5, 0)]
    else:
        moves = [(0, 0)]
        monkeypatch.setattr(
            bot, "_internal_candidate_coordinates", lambda *args: []
        )

    result = bot.select_move(board, moves)
    diagnostics = bot.get_search_diagnostics()
    stats = bot.get_search_stats()
    diagnostics.validate(stats)

    if mode == "no-root":
        assert result is None
        assert diagnostics.root.preparation_calls == 0
        assert stats.nodes_visited == 0
    elif mode == "illegal-root":
        assert result is None
        assert diagnostics.root.generated_candidates == 2
        assert diagnostics.root.unique_candidates == 1
        assert diagnostics.root.illegal_candidates == 1
        assert stats.nodes_visited == 0
    else:
        assert result == (0, 0)
        assert diagnostics.internal.preparation_calls == 1
        assert diagnostics.internal.generated_candidates == 0
        assert stats.nodes_visited == stats.leaf_nodes_evaluated == 1


def test_failed_preparation_cleans_tracking_and_next_search_resets(monkeypatch):
    bot = HeuristicMinimaxBot(
        Player.BLACK, board_size=5, depth=1, enable_diagnostics=True
    )
    original_score = bot._score_tactical_result

    def fail(*args, **kwargs):
        raise RuntimeError("scoring failed")

    monkeypatch.setattr(bot, "_score_tactical_result", fail)

    with pytest.raises(RuntimeError, match="scoring failed"):
        bot.select_move(Board(5), [(0, 0)])

    assert bot._diagnostic_parent_groups is None

    monkeypatch.setattr(bot, "_score_tactical_result", original_score)
    assert bot.select_move(Board(5), [(0, 0)]) == (0, 0)
    diagnostics = bot.get_search_diagnostics()
    diagnostics.validate(bot.get_search_stats())
    assert diagnostics.root.legal_candidates == 1
    assert diagnostics.root.scored_candidates == 1