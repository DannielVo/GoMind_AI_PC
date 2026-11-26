"""independent tactical move scoring tests."""

import itertools
import random
import pytest
import bots.minimax_bot as minimax_module
from bots.minimax_bot import (
    HeuristicMinimaxBot,
    SearchStats,
    TACTICAL_ATARI_DEFENSE_WEIGHT,
    TACTICAL_CAPTURE_WEIGHT,
    TACTICAL_CENTER_WEIGHT,
    TACTICAL_CONNECTION_WEIGHT,
    TACTICAL_CREATE_ATARI_WEIGHT,
    TACTICAL_LIBERTY_WEIGHT,
    TACTICAL_SELF_ATARI_PENALTY,
)
from core.board import Board, Player


def make_board(black=(), white=(), size=5):
    """Build a local fixture and reject overlaps or zero-liberty groups."""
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


def make_capture_board(player=Player.BLACK, multiple=False):
    if multiple:
        friendly = (
            (0, 2), (1, 3), (0, 1),
            (1, 0), (2, 0), (3, 1),
        )
        enemy = ((1, 2), (1, 1), (2, 1))
    else:
        friendly = ((1, 1), (3, 1), (2, 0))
        enemy = ((2, 1),)

    if player is Player.BLACK:
        return make_board(black=friendly, white=enemy)

    return make_board(black=enemy, white=friendly)


def make_atari_board(defensive_capture=False, false_escape=False):
    black = [(2, 2)]
    white = [(1, 2), (2, 1), (3, 2)]

    if defensive_capture:
        black.extend([(0, 2), (1, 1)])

    if false_escape:
        white.extend([(1, 3), (3, 3)])

    return make_board(black=black, white=white)


def make_ko_board():
    return make_board(
        black=((1, 0), (0, 1), (2, 1)),
        white=((1, 1), (0, 2), (2, 2), (1, 3)),
    )


def score(board, move, player=Player.BLACK, previous_board=None):
    bot = HeuristicMinimaxBot(player, board_size=board.size)
    result = bot._score_tactical_move(
        board, player, move, previous_board
    )
    assert result is not None
    return result


@pytest.mark.parametrize("player", [Player.BLACK, Player.WHITE])
def test_capture_contribution_is_unique_and_scales_with_stones(player):
    bot = HeuristicMinimaxBot(player.opposite, board_size=5)
    single = make_capture_board(player)
    multiple = make_capture_board(player, multiple=True)

    one = bot._score_tactical_move(single, player, (2, 2))
    three = bot._score_tactical_move(multiple, player, (2, 2))

    assert one is not None
    assert three is not None
    assert one.capture == TACTICAL_CAPTURE_WEIGHT
    assert three.capture == 3 * TACTICAL_CAPTURE_WEIGHT
    assert three.capture > one.capture

    assert three.create_atari == 0.0
    assert three.self_atari_penalty == 0.0
    assert one.self_atari_penalty == 0.0


def test_escape_rescues_atari_without_duplicate_liberty_reward():
    board = make_atari_board()
    result = score(board, (2, 3))

    assert result.atari_defense == TACTICAL_ATARI_DEFENSE_WEIGHT
    assert result.liberty_improvement == 0.0
    assert result.self_atari_penalty == 0.0


def test_defensive_capture_rescues_group_not_adjacent_to_move():
    board = make_atari_board(defensive_capture=True)
    result = score(board, (1, 3))

    assert (2, 2) not in board._neighbors(1, 3)
    assert result.capture == TACTICAL_CAPTURE_WEIGHT
    assert result.atari_defense == TACTICAL_ATARI_DEFENSE_WEIGHT


def test_false_escape_gets_no_defense_reward():
    board = make_atari_board(false_escape=True)
    result = score(board, (2, 3))

    assert result.atari_defense == 0.0
    assert result.liberty_improvement == 0.0
    assert result.self_atari_penalty == TACTICAL_SELF_ATARI_PENALTY


def test_same_rescued_group_is_counted_once():
    board = make_board(
        black=((1, 2), (1, 1), (2, 1)),
        white=(
            (0, 2), (1, 3), (0, 1),
            (1, 0), (2, 0), (3, 1),
        ),
    )
    result = score(board, (2, 2))

    assert result.atari_defense == TACTICAL_ATARI_DEFENSE_WEIGHT
    assert result.connection == 0.0
    assert result.liberty_improvement == 0.0


def test_connecting_two_atari_groups_rescues_each_original_group_once():
    board = make_board(
        black=((1, 2), (2, 1)),
        white=((0, 2), (1, 1), (1, 3), (2, 0), (3, 1)),
    )
    result = score(board, (2, 2))

    assert result.atari_defense == 2 * TACTICAL_ATARI_DEFENSE_WEIGHT
    assert result.connection == TACTICAL_CONNECTION_WEIGHT
    assert result.liberty_improvement == 0.0


def test_new_atari_counts_connected_enemy_group_once():
    board = make_board(
        black=((0, 2), (0, 1), (1, 0), (2, 0), (3, 1)),
        white=((1, 2), (1, 1), (2, 1)),
    )
    _, old_liberties = board._group_and_liberties(1, 2)
    assert old_liberties == {(2, 2), (1, 3)}

    result = score(board, (2, 2))

    assert result.capture == 0.0
    assert result.create_atari == TACTICAL_CREATE_ATARI_WEIGHT


def test_existing_atari_is_not_rewarded_as_new_atari():
    board = make_capture_board()
    result = score(board, (4, 4))

    _, liberties = board._group_and_liberties(2, 1)
    assert liberties == {(2, 2)}
    assert result.create_atari == 0.0


def test_relevant_liberty_improvement_is_rewarded():
    board = make_board(black=((2, 2),))
    result = score(board, (2, 3))

    assert result.liberty_improvement == 2 * TACTICAL_LIBERTY_WEIGHT
    assert result.atari_defense == 0.0
    assert result.connection == 0.0


def test_connection_compares_union_of_shared_original_liberties():
    board = make_board(black=((1, 2), (2, 1)))
    result = score(board, (2, 2))

    assert result.connection == TACTICAL_CONNECTION_WEIGHT
    assert result.liberty_improvement == TACTICAL_LIBERTY_WEIGHT


def test_multiple_adjacent_stones_of_same_group_are_not_connections():
    board = make_board(black=((1, 2), (1, 1), (2, 1)))
    result = score(board, (2, 2))

    assert result.connection == 0.0
    assert result.liberty_improvement == TACTICAL_LIBERTY_WEIGHT


def test_legal_self_atari_receives_penalty():
    board = make_board(white=((1, 2), (2, 1), (3, 2)))
    result = score(board, (2, 2))

    assert result.capture == 0.0
    assert result.self_atari_penalty == TACTICAL_SELF_ATARI_PENALTY


def test_capture_can_legally_remain_self_atari():
    board = make_ko_board()
    result = score(board, (1, 2))

    assert result.capture == TACTICAL_CAPTURE_WEIGHT
    assert result.self_atari_penalty == TACTICAL_SELF_ATARI_PENALTY
    assert result.create_atari == TACTICAL_CREATE_ATARI_WEIGHT
    assert result.atari_defense == TACTICAL_ATARI_DEFENSE_WEIGHT


@pytest.mark.parametrize(
    "move",
    [(2, 2), (-1, 2), (5, 2), (2, -1), (2, 5)],
    ids=["occupied", "left", "right", "top", "bottom"],
)
def test_occupied_and_out_of_bounds_moves_return_none(move):
    board = make_board(black=((2, 2),))
    original = board.copy()
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)

    assert bot._score_tactical_move(board, Player.BLACK, move) is None
    assert board.grid == original.grid


def test_illegal_suicide_returns_none():
    board = make_board(
        white=((1, 2), (2, 1), (3, 2), (2, 3))
    )
    original = board.copy()
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)

    assert bot._score_tactical_move(
        board, Player.BLACK, (2, 2)
    ) is None
    assert board.grid == original.grid


def test_simple_ko_is_respected_and_history_is_unchanged():
    before = make_ko_board()
    after, _ = before.simulate_move(Player.BLACK, 1, 2)
    assert after is not None
    before_copy = before.copy()
    after_copy = after.copy()
    bot = HeuristicMinimaxBot(Player.WHITE, board_size=5)

    assert bot._score_tactical_move(
        after, Player.WHITE, (1, 1), previous_board=before
    ) is None

    assert bot._score_tactical_move(
        after, Player.WHITE, (1, 1)
    ) is not None

    assert before.grid == before_copy.grid
    assert after.grid == after_copy.grid


@pytest.mark.parametrize(
    "size,move,expected",
    [
        (5, (2, 2), 1.0),
        (6, (2, 2), 0.8),
        (9, (4, 4), 1.0),
    ],
)
def test_center_preference_is_dynamic_and_secondary(size, move, expected):
    board = Board(size)
    central = score(board, move)
    corner = score(board, (0, 0))

    assert central.center_preference == pytest.approx(expected)
    assert corner.center_preference == 0.0
    assert central.total == pytest.approx(central.center_preference)
    assert 0.0 < central.center_preference <= TACTICAL_CENTER_WEIGHT
    assert TACTICAL_CENTER_WEIGHT < min(
        TACTICAL_CAPTURE_WEIGHT,
        TACTICAL_ATARI_DEFENSE_WEIGHT,
        TACTICAL_CREATE_ATARI_WEIGHT,
        TACTICAL_LIBERTY_WEIGHT,
        TACTICAL_CONNECTION_WEIGHT,
        TACTICAL_SELF_ATARI_PENALTY,
    )


def test_scoring_is_deterministic_and_preserves_inputs_and_random_state():
    board = Board(5)
    previous = None
    player = Player.BLACK

    for x, y in (
        (2, 2), (1, 2),
        (0, 2), (2, 1),
        (1, 1), (3, 2),
    ):
        child, _ = board.simulate_move(player, x, y, previous)
        assert child is not None
        previous, board = board, child
        player = player.opposite

    assert previous is not None
    original = board.copy()
    original_previous = previous.copy()
    candidates = [(2, 3), (1, 3), (4, 4)]
    original_candidates = candidates[:]
    bot = HeuristicMinimaxBot(player, board_size=5)
    random_state = random.getstate()

    first = [
        bot._score_tactical_move(board, player, move, previous)
        for move in candidates
    ]
    second = [
        bot._score_tactical_move(board, player, move, previous)
        for move in candidates
    ]

    assert all(result is not None for result in first)
    assert first == second
    assert board.grid == original.grid
    assert previous.grid == original_previous.grid
    assert candidates == original_candidates
    assert random.getstate() == random_state


def test_one_simulation_per_candidate_and_trusted_result_reuse(monkeypatch):
    board = make_capture_board(multiple=True)
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)
    child, captured = board.simulate_move(Player.BLACK, 2, 2)
    assert child is not None
    captured_copy = captured[:]
    child_copy = child.copy()
    original_simulate = Board.simulate_move
    calls = []

    def tracked_simulate(self, player, x, y, previous_board=None):
        calls.append((player, x, y, previous_board))
        return original_simulate(self, player, x, y, previous_board)

    monkeypatch.setattr(Board, "simulate_move", tracked_simulate)

    normal = bot._score_tactical_move(
        board, Player.BLACK, (2, 2)
    )
    assert len(calls) == 1

    def forbidden_simulation(*args, **kwargs):
        raise AssertionError("Trusted result scoring must not simulate.")

    monkeypatch.setattr(Board, "simulate_move", forbidden_simulation)

    reused = bot._score_tactical_result(
        board, Player.BLACK, (2, 2), child, captured
    )

    assert reused == normal
    assert captured == captured_copy
    assert child.grid == child_copy.grid


def test_scoring_does_not_change_search_statistics_or_enter_search(monkeypatch):
    ticks = itertools.count(start=10.0, step=0.125)
    monkeypatch.setattr(
        minimax_module.time,
        "perf_counter",
        lambda: next(ticks),
    )
    board = Board(5)
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5, depth=2)
    candidates = [(0, 0)]

    assert bot.select_move(board, candidates) == (0, 0)
    expected = SearchStats(
        depth=2,
        nodes_visited=16,
        leaf_nodes_evaluated=15,
        cutoffs=0,
        elapsed_ms=125.0,
    )
    assert bot.get_search_stats() == expected

    assert bot._score_tactical_move(
        board, Player.BLACK, (2, 2)
    ) is not None
    assert bot.get_search_stats() == expected

    original_result = bot._score_tactical_result
    scored = []

    def tracked_result(board, player, move, child, captured):
        scored.append((move, child))
        return original_result(board, player, move, child, captured)

    def forbidden_validation_wrapper(*args, **kwargs):
        raise AssertionError("Search must reuse validated simulation results.")

    monkeypatch.setattr(
        bot, "_score_tactical_result", tracked_result
    )
    monkeypatch.setattr(
        bot, "_score_tactical_move", forbidden_validation_wrapper
    )

    assert bot.select_move(board, candidates) == (0, 0)
    assert scored
    assert bot.get_search_stats() == expected
    assert candidates == [(0, 0)]


def test_existing_defensive_generation_remains_unchanged(monkeypatch):
    board = make_atari_board(defensive_capture=True)
    original_board = board.copy()
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)

    defensive_before = bot._get_defensive_moves(board, Player.BLACK)
    candidates_before = bot._generate_legal_moves(board, Player.BLACK)

    assert (2, 3) in defensive_before
    assert (1, 3) in defensive_before

    for move in ((2, 3), (1, 3)):
        result = bot._score_tactical_move(board, Player.BLACK, move)
        assert result is not None
        assert result.atari_defense > 0.0

    original_result = bot._score_tactical_result
    scored = []

    def tracked_result(board, player, move, child, captured):
        scored.append(move)
        return original_result(board, player, move, child, captured)

    monkeypatch.setattr(
        bot, "_score_tactical_result", tracked_result
    )

    prepared = bot._generate_ordered_moves(board, Player.BLACK)

    assert scored
    assert [candidate.move for candidate in prepared] == candidates_before
    assert set(defensive_before) <= {
        candidate.move for candidate in prepared
    }
    flags = [candidate.is_defensive for candidate in prepared]
    assert flags == sorted(flags, reverse=True)
    assert bot._get_defensive_moves(
        board, Player.BLACK
    ) == defensive_before
    assert board.grid == original_board.grid