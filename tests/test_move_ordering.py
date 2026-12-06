"""unified candidate preparation and search integration."""

import math
import random
import pytest
import bots.minimax_bot as minimax_module
from bots.minimax_bot import (
    HeuristicMinimaxBot,
    OrderedMove,
    TacticalMoveScore,
)
from core.board import Board, Player


def position(black=(), white=(), size=5):
    board = Board(size)
    occupied = set()

    for player, points in (
        (Player.BLACK, black),
        (Player.WHITE, white),
    ):
        for point in points:
            assert board.in_bounds(*point)
            assert point not in occupied
            occupied.add(point)
            board.set(*point, player.value)

    seen = set()
    for y in range(size):
        for x in range(size):
            if board.get(x, y) == 0 or (x, y) in seen:
                continue
            group, liberties = board._group_and_liberties(x, y)
            assert liberties
            seen.update(group)

    return board


def ko_position():
    return position(
        black=((1, 0), (0, 1), (2, 1)),
        white=((1, 1), (0, 2), (2, 2), (1, 3)),
    )


@pytest.mark.parametrize("player", [Player.BLACK, Player.WHITE])
def test_capture_ordering_uses_current_player(player):
    friendly = ((1, 1), (3, 1), (2, 0))
    enemy = ((2, 1),)
    board = (
        position(black=friendly, white=enemy)
        if player is Player.BLACK
        else position(black=enemy, white=friendly)
    )
    bot = HeuristicMinimaxBot(player.opposite, board_size=5)

    prepared = bot._prepare_ordered_moves(
        board, player, [(4, 4), (2, 2)]
    )

    assert [candidate.move for candidate in prepared] == [
        (2, 2), (4, 4)
    ]
    assert prepared[0].score.capture > prepared[1].score.capture
    assert prepared[0].child.get(2, 2) == player.value
    assert prepared[0].child.get(2, 1) == 0


def test_new_atari_receives_ordering_priority():
    board = position(
        black=((0, 2), (0, 1), (1, 0), (2, 0), (3, 1)),
        white=((1, 2), (1, 1), (2, 1)),
    )
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)

    prepared = bot._prepare_ordered_moves(
        board, Player.BLACK, [(4, 4), (2, 2)]
    )

    assert prepared[0].move == (2, 2)
    assert prepared[0].score.create_atari > 0.0


def test_self_atari_penalty_affects_order():
    board = position(white=((1, 2), (2, 1), (3, 2)))
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)

    prepared = bot._prepare_ordered_moves(
        board, Player.BLACK, [(2, 2), (0, 4)]
    )

    assert [candidate.move for candidate in prepared] == [
        (0, 4), (2, 2)
    ]
    assert prepared[1].score.self_atari_penalty > 0.0


def test_defensive_priority_precedes_a_larger_nondefensive_score(monkeypatch):
    board = Board(5)
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)

    def controlled_score(board, player, move, child, captured, *, parent_group_cache=None):
        if move == (0, 0):
            return TacticalMoveScore(atari_defense=120.0)
        return TacticalMoveScore(capture=1000.0)

    monkeypatch.setattr(bot, "_score_tactical_result", controlled_score)

    prepared = bot._prepare_ordered_moves(
        board, Player.BLACK, [(1, 0), (0, 0)]
    )

    assert prepared[0].move == (0, 0)
    assert prepared[0].is_defensive
    assert prepared[0].score.total < prepared[1].score.total


def test_defensive_capture_coverage_and_false_escape():
    board = position(
        black=((2, 2), (0, 2), (1, 1)),
        white=((1, 2), (2, 1), (3, 2)),
    )
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)
    legacy = bot._get_defensive_moves(board, Player.BLACK)

    prepared = bot._generate_ordered_moves(board, Player.BLACK)
    by_move = {candidate.move: candidate for candidate in prepared}

    assert (2, 2) not in board._neighbors(1, 3)
    assert set(legacy) <= set(by_move)
    assert by_move[(1, 3)].is_defensive
    assert by_move[(2, 3)].is_defensive
    assert prepared[0].is_defensive

    false_escape = position(
        black=((2, 2),),
        white=((1, 2), (2, 1), (3, 2), (1, 3), (3, 3)),
    )
    false_candidate = bot._prepare_ordered_moves(
        false_escape, Player.BLACK, [(2, 3)]
    )[0]
    assert not false_candidate.is_defensive


def test_more_than_fifteen_defenses_follow_documented_limit(monkeypatch):
    board = Board(5)
    moves = [(x, y) for y in range(5) for x in range(5)]
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)

    def controlled_score(board, player, move, child, captured, *, parent_group_cache=None):
        index = move[1] * 5 + move[0]
        if index < 17:
            return TacticalMoveScore(
                atari_defense=120.0, capture=float(index)
            )
        return TacticalMoveScore(capture=10000.0)

    monkeypatch.setattr(bot, "_score_tactical_result", controlled_score)

    prepared = bot._prepare_ordered_moves(
        board, Player.BLACK, moves, limit=15
    )

    assert len(prepared) == 15
    assert all(candidate.is_defensive for candidate in prepared)
    assert [candidate.move for candidate in prepared] == [
        moves[index] for index in range(16, 1, -1)
    ]


def test_direct_capture_is_added_outside_friendly_adjacency():
    board = position(
        black=(
            (1, 1), (3, 1), (1, 3), (3, 3),
            (6, 7), (7, 6), (8, 7),
        ),
        white=((7, 7),),
        size=9,
    )
    bot = HeuristicMinimaxBot(Player.BLACK)
    adjacent = {
        (x, y)
        for y in range(9)
        for x in range(9)
        if board.get(x, y) == 0
        and any(
            board.get(nx, ny) == Player.BLACK.value
            for nx, ny in board._neighbors(x, y)
        )
    }

    assert len(adjacent) >= 12
    assert (7, 8) not in adjacent
    assert (7, 8) in bot._internal_candidate_coordinates(
        board, Player.BLACK
    )
    assert (7, 8) in bot._generate_legal_moves(board, Player.BLACK)


def test_equal_scores_use_row_major_order_without_randomness(monkeypatch):
    board = Board(5)
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)
    moves = [(2, 1), (1, 2), (0, 1), (2, 1)]
    original = moves[:]
    state = random.getstate()

    monkeypatch.setattr(
        bot,
        "_score_tactical_result",
        lambda *args, **kwargs: TacticalMoveScore(),
    )

    first = bot._prepare_ordered_moves(board, Player.BLACK, moves)
    second = bot._prepare_ordered_moves(
        board, Player.BLACK, list(reversed(moves))
    )
    third = bot._prepare_ordered_moves(
        board, Player.BLACK, list(set(moves))
    )

    expected = [(0, 1), (2, 1), (1, 2)]
    assert [candidate.move for candidate in first] == expected
    assert [candidate.move for candidate in second] == expected
    assert [candidate.move for candidate in third] == expected
    assert moves == original
    assert random.getstate() == state


def test_illegal_candidates_do_not_consume_slots(monkeypatch):
    board = position(black=((2, 2),))
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)
    legal = [
        (x, y)
        for y in range(5)
        for x in range(5)
        if (x, y) != (2, 2)
    ][:20]
    scored = []

    def controlled_score(board, player, move, child, captured, *, parent_group_cache=None):
        assert child is not None
        scored.append(move)
        return TacticalMoveScore()

    monkeypatch.setattr(bot, "_score_tactical_result", controlled_score)

    prepared = bot._prepare_ordered_moves(
        board,
        Player.BLACK,
        [(-1, 0), (5, 0), (2, 2)] + legal,
        limit=15,
    )

    assert len(prepared) == 15
    assert len(scored) == 20
    assert set(scored) == set(legal)
    assert all(candidate.move in legal for candidate in prepared)


def test_suicide_is_excluded_from_prepared_candidates():
    board = position(
        white=((1, 2), (2, 1), (3, 2), (2, 3))
    )
    original = board.copy()
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)

    prepared = bot._prepare_ordered_moves(
        board, Player.BLACK, [(2, 2), (0, 0)]
    )

    assert [candidate.move for candidate in prepared] == [(0, 0)]
    assert board.grid == original.grid


def test_preparation_respects_ko_and_does_not_cache_across_contexts():
    before = ko_position()
    after, _ = before.simulate_move(Player.BLACK, 1, 2)
    assert after is not None
    original_before = before.copy()
    original_after = after.copy()
    bot = HeuristicMinimaxBot(Player.WHITE, board_size=5)

    allowed = bot._prepare_ordered_moves(
        after, Player.WHITE, [(1, 1)]
    )
    forbidden = bot._prepare_ordered_moves(
        after, Player.WHITE, [(1, 1)], previous_board=before
    )
    repeated = bot._prepare_ordered_moves(
        after.copy(), Player.WHITE, [(1, 1)]
    )

    assert len(allowed) == 1
    assert forbidden == []
    assert allowed[0].child.grid == before.grid
    assert allowed[0].child is not repeated[0].child
    assert after.grid == original_after.grid
    assert before.grid == original_before.grid

    assert bot.select_move(
        after, [(1, 1)], previous_board=before
    ) is None
    assert bot.get_search_stats().nodes_visited == 0


def test_root_has_no_limit_and_reuses_scored_children(monkeypatch):
    board = Board(5)
    original_board = board.copy()
    moves = [(x, y) for y in range(5) for x in range(5)]
    original_moves = moves[:]
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5, depth=1)
    original_simulate = Board.simulate_move
    original_score = bot._score_tactical_result
    simulated = []
    scored_children = {}
    evaluated = []

    def tracked_simulate(self, player, x, y, previous_board=None):
        assert self is board
        simulated.append((x, y))
        return original_simulate(self, player, x, y, previous_board)

    def tracked_score(
        board, player, move, child, captured, *, parent_group_cache=None
    ):
        scored_children[move] = child
        return original_score(
            board,
            player,
            move,
            child,
            captured,
            parent_group_cache=parent_group_cache,
        )

    def evaluate(child, max_player):
        evaluated.append(child)
        return 0.0

    monkeypatch.setattr(Board, "simulate_move", tracked_simulate)
    monkeypatch.setattr(bot, "_score_tactical_result", tracked_score)
    monkeypatch.setattr(bot, "_evaluate", evaluate)
    monkeypatch.setattr(minimax_module.random, "choice", lambda items: items[0])

    selected = bot.select_move(board, moves)

    assert selected in moves
    assert len(simulated) == len(set(simulated)) == 25
    assert len(scored_children) == len(evaluated) == 25
    assert {id(child) for child in evaluated} == {
        id(child) for child in scored_children.values()
    }
    assert board.grid == original_board.grid
    assert moves == original_moves
    stats = bot.get_search_stats()
    assert (stats.nodes_visited, stats.leaf_nodes_evaluated, stats.cutoffs) == (
        25, 25, 0
    )


def test_internal_preparation_deduplicates_and_reuses_children(monkeypatch):
    previous = Board(5)
    board, _ = previous.simulate_move(Player.BLACK, 0, 0)
    assert board is not None
    original_board = board.copy()
    original_previous = previous.copy()
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)
    original_simulate = Board.simulate_move
    original_score = bot._score_tactical_result
    calls = []
    scored_children = []
    evaluated = []

    monkeypatch.setattr(
        bot,
        "_internal_candidate_coordinates",
        lambda *args: [(1, 0), (2, 0), (1, 0)],
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("The active path must reuse trusted results.")

    monkeypatch.setattr(bot, "_score_tactical_move", forbidden)
    monkeypatch.setattr(bot, "_get_defensive_moves", forbidden)

    def tracked_simulate(self, player, x, y, previous_board=None):
        assert self is board
        assert player is Player.WHITE
        assert previous_board is previous
        calls.append((x, y))
        return original_simulate(self, player, x, y, previous_board)

    def tracked_score(
        board, player, move, child, captured, *, parent_group_cache=None
    ):
        assert player is Player.WHITE
        scored_children.append(child)
        return original_score(
            board,
            player,
            move,
            child,
            captured,
            parent_group_cache=parent_group_cache,
        )

    def evaluate(child, max_player):
        evaluated.append(child)
        return 0.0

    monkeypatch.setattr(Board, "simulate_move", tracked_simulate)
    monkeypatch.setattr(bot, "_score_tactical_result", tracked_score)
    monkeypatch.setattr(bot, "_evaluate", evaluate)

    value = bot._minimax(
        board, 1, False, Player.BLACK,
        -math.inf, math.inf, previous_board=previous,
    )

    assert value == 0.0
    assert len(calls) == len(set(calls)) == 2
    assert {id(child) for child in scored_children} == {
        id(child) for child in evaluated
    }
    assert board.grid == original_board.grid
    assert previous.grid == original_previous.grid
    stats = bot.get_search_stats()
    assert (stats.nodes_visited, stats.leaf_nodes_evaluated, stats.cutoffs) == (
        3, 2, 0
    )


class Tree:
    def __init__(self, value=0.0, children=()):
        self.value = value
        self.children = list(children)


@pytest.mark.parametrize("maximizing", [True, False])
def test_same_tree_value_is_preserved_with_an_earlier_cutoff(
    monkeypatch, maximizing
):
    sign = 1 if maximizing else -1
    a = Tree(children=[Tree(sign * 5), Tree(sign * 6)])
    b = Tree(children=[Tree(sign * 4), Tree(sign * 100)])
    root = Tree(children=[a, b])

    for favorable in (True, False):
        bot = HeuristicMinimaxBot(Player.BLACK)
        seen = []

        def generate(board, player, previous_board=None):
            seen.append((board, player, previous_board))
            candidates = [
                OrderedMove((index, 0), child, TacticalMoveScore())
                for index, child in enumerate(board.children)
            ]
            if board is root and not favorable:
                candidates.reverse()
            return candidates

        monkeypatch.setattr(bot, "_generate_ordered_moves", generate)
        monkeypatch.setattr(
            bot, "_evaluate", lambda board, player: board.value
        )

        value = bot._minimax(
            root, 2, maximizing, Player.BLACK, -math.inf, math.inf
        )

        assert value == sign * 5
        root_player = Player.BLACK if maximizing else Player.WHITE
        assert seen[0] == (root, root_player, None)
        assert all(
            player is root_player.opposite and previous is root
            for board, player, previous in seen[1:]
        )

        stats = bot.get_search_stats()
        expected = (6, 3, 1) if favorable else (7, 4, 0)
        assert (
            stats.nodes_visited,
            stats.leaf_nodes_evaluated,
            stats.cutoffs,
        ) == expected


def test_changing_selected_top_fifteen_can_change_value(monkeypatch):
    board = Board(5)
    values = []

    for include_target in (True, False):
        bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)

        def controlled_score(board, player, move, child, captured, *, parent_group_cache=None):
            priority = 0.0
            if move == (0, 0):
                priority = 1000.0 if include_target else -1000.0
            return TacticalMoveScore(capture=priority)

        monkeypatch.setattr(bot, "_score_tactical_result", controlled_score)
        monkeypatch.setattr(
            bot,
            "_evaluate",
            lambda child, player: (
                100.0 if child.get(0, 0) == Player.BLACK.value else 0.0
            ),
        )

        values.append(
            bot._minimax(
                board, 1, True, Player.BLACK, -math.inf, math.inf
            )
        )
        assert bot.get_search_stats().leaf_nodes_evaluated == 15

    assert values == [100.0, 0.0]


def test_root_full_windows_and_final_tie_policy(monkeypatch):
    board = Board(5)
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5, depth=2)
    moves = [(0, 0), (1, 0)]
    windows = []
    choices = []

    def minimax(**kwargs):
        windows.append(kwargs)
        return 0.0

    def choose(items):
        choices.append(list(items))
        return items[-1]

    monkeypatch.setattr(bot, "_minimax", minimax)
    monkeypatch.setattr(minimax_module.random, "choice", choose)

    assert bot.select_move(board, moves) == (0, 0)

    assert len(windows) == 2
    for call in windows:
        assert call["alpha"] == -math.inf
        assert call["beta"] == math.inf
        assert call["depth"] == 1
        assert call["maximizing"] is False
        assert call["max_player"] is Player.BLACK
        assert call["previous_board"] is board

    assert choices == [[(1, 0), (0, 0)]]
    assert moves == [(0, 0), (1, 0)]