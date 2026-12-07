import itertools
import random
import pytest
import bots.minimax_bot as minimax_module
from bots.minimax_bot import (
    HeuristicMinimaxBot,
    SearchStats,
    TacticalMoveScore,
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

    def tracked_result(
        board, player, move, child, captured, *, parent_group_cache=None
    ):
        scored.append((move, child))
        return original_result(
            board,
            player,
            move,
            child,
            captured,
            parent_group_cache=parent_group_cache,
        )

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

    def tracked_result(
        board, player, move, child, captured, *, parent_group_cache=None
    ):
        scored.append(move)
        return original_result(
            board,
            player,
            move,
            child,
            captured,
            parent_group_cache=parent_group_cache,
        )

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


@pytest.mark.parametrize("player", [Player.BLACK, Player.WHITE])
def test_shared_preparation_matches_standalone_scores(player):
    fixtures = [
        make_capture_board(multiple=True),
        make_atari_board(defensive_capture=True),
        make_atari_board(false_escape=True),
        make_board(black=((1, 2), (2, 1))),
        make_board(
            black=((0, 2), (0, 1), (1, 0), (2, 0), (3, 1)),
            white=((1, 2), (1, 1), (2, 1)),
        ),
    ]
    coverage = set()
    random_state = random.getstate()

    for fixture in fixtures:
        board = fixture.copy()
        if player is Player.WHITE:
            for y in range(board.size):
                for x in range(board.size):
                    value = board.get(x, y)
                    if value:
                        board.set(x, y, 3 - value)

        original = board.copy()
        bot = HeuristicMinimaxBot(player.opposite, board_size=5)
        moves = [
            (x, y)
            for y in range(board.size)
            for x in range(board.size)
        ]
        moves.reverse()
        original_moves = moves[:]
        expected_scores = {}
        expected_children = {}

        for move in moves:
            result = bot._score_tactical_move(board, player, move)
            if result is None:
                continue

            child, _ = board.simulate_move(player, *move)
            assert child is not None
            expected_scores[move] = result
            expected_children[move] = child.grid
            coverage.update(
                name
                for name, value in vars(result).items()
                if value != 0.0
            )

        prepared = bot._prepare_ordered_moves(board, player, moves)
        expected_order = sorted(
            expected_scores,
            key=lambda move: (
                not (expected_scores[move].atari_defense > 0.0),
                -expected_scores[move].total,
                move[1],
                move[0],
            ),
        )

        assert [candidate.move for candidate in prepared] == expected_order
        for candidate in prepared:
            expected = expected_scores[candidate.move]
            assert candidate.score == expected
            assert candidate.score.total == expected.total
            assert candidate.child.grid == expected_children[candidate.move]

        assert board.grid == original.grid
        assert moves == original_moves

    assert coverage == {
        "capture",
        "atari_defense",
        "create_atari",
        "liberty_improvement",
        "connection",
        "center_preference",
        "self_atari_penalty",
    }
    assert random.getstate() == random_state


def test_explicit_empty_parent_cache_is_lazy_immutable_and_child_local(monkeypatch):
    board = make_board(black=((1, 1), (2, 1), (4, 4)))
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)
    moves = [(0, 1), (3, 1)]
    simulations = []
    expected = []

    for move in moves:
        child, captured = board.simulate_move(Player.BLACK, *move)
        assert child is not None
        simulations.append((move, child, captured))
        expected.append(
            bot._score_tactical_move(board, Player.BLACK, move)
        )

    original_group = Board._group_and_liberties
    parent_starts = []
    child_starts = []

    def tracked_group(self, x, y):
        if self is board:
            parent_starts.append((x, y))
        else:
            child_starts.append((id(self), x, y))
        return original_group(self, x, y)

    monkeypatch.setattr(Board, "_group_and_liberties", tracked_group)

    shared = {}
    actual = [
        bot._score_tactical_result(
            board,
            Player.BLACK,
            move,
            child,
            captured,
            parent_group_cache=shared,
        )
        for move, child, captured in simulations
    ]

    assert actual == expected
    assert parent_starts == [(1, 1)]
    assert len(child_starts) == 2
    assert {item[0] for item in child_starts} == {
        id(child) for _, child, _ in simulations
    }

    assert set(shared) == {(1, 1), (2, 1)}
    assert shared[(1, 1)] is shared[(2, 1)]
    group, liberties = shared[(1, 1)]
    assert isinstance(group, frozenset)
    assert isinstance(liberties, frozenset)
    assert group == {(1, 1), (2, 1)}
    assert (4, 4) not in shared

    assert [item.liberty_improvement for item in actual] == [
        TACTICAL_LIBERTY_WEIGHT,
        2 * TACTICAL_LIBERTY_WEIGHT,
    ]
    assert bot.get_search_diagnostics() is None

def test_parent_cache_is_fresh_for_changed_and_different_boards(monkeypatch):
    pristine = make_board(black=((1, 1), (2, 1)))
    board = pristine.copy()
    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)
    original_score = bot._score_tactical_result
    caches = []
    moves = [(0, 1), (3, 1)]

    def tracked_score(
        board, player, move, child, captured, *, parent_group_cache=None
    ):
        if parent_group_cache is not None:
            caches.append(parent_group_cache)
        return original_score(
            board,
            player,
            move,
            child,
            captured,
            parent_group_cache=parent_group_cache,
        )

    monkeypatch.setattr(bot, "_score_tactical_result", tracked_score)

    for index, parent in enumerate((board, board, pristine)):
        if index == 1:
            board.set(1, 0, Player.WHITE.value)

        expected = {
            move: bot._score_tactical_move(parent, Player.BLACK, move)
            for move in moves
        }
        prepared = bot._prepare_ordered_moves(parent, Player.BLACK, moves)
        assert {
            candidate.move: candidate.score for candidate in prepared
        } == expected

    assert len(caches) == 6
    assert caches[0] is caches[1]
    assert caches[2] is caches[3]
    assert caches[4] is caches[5]
    assert caches[0] is not caches[2]
    assert caches[0] is not caches[4]
    assert caches[2] is not caches[4]

    assert caches[0][(1, 1)][1] != caches[2][(1, 1)][1]
    assert caches[0][(1, 1)] == caches[4][(1, 1)]

def test_shared_cache_preserves_complete_search_behavior(monkeypatch):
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
    original_board = board.copy()
    original_previous = previous.copy()
    moves = [(1, 3), (2, 3)]
    original_moves = moves[:]

    reference = HeuristicMinimaxBot(
        player, board_size=5, depth=3, enable_diagnostics=True
    )
    optimized = HeuristicMinimaxBot(
        player, board_size=5, depth=3, enable_diagnostics=True
    )
    original_reference_score = reference._score_tactical_result

    def unshared_score(
        board, player, move, child, captured, *, parent_group_cache=None
    ):
        # Preserve per-candidate parent analysis as the reference.
        return original_reference_score(
            board, player, move, child, captured
        )

    monkeypatch.setattr(
        reference, "_score_tactical_result", unshared_score
    )

    observations = []
    diagnostics = []
    saved_random_state = random.getstate()

    try:
        for bot in (reference, optimized, optimized):
            random.seed(42)
            move = bot.select_move(board, moves, previous)
            stats = bot.get_search_stats()
            diagnostic = bot.get_search_diagnostics()
            diagnostic.validate(stats)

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
            diagnostics.append(diagnostic)
    finally:
        random.setstate(saved_random_state)

    assert observations[0] == observations[1] == observations[2]

    before, after, repeated_search = diagnostics
    assert before.root == after.root
    assert before.internal == after.internal
    assert before.max_cutoff_positions == after.max_cutoff_positions
    assert before.min_cutoff_positions == after.min_cutoff_positions
    assert before.child_group_traversals == after.child_group_traversals
    assert after.parent_group_traversals <= before.parent_group_traversals
    assert after.repeated_parent_group_traversals == 0
    assert after == repeated_search

    assert board.grid == original_board.grid
    assert previous.grid == original_previous.grid
    assert moves == original_moves

def test_failed_preparation_does_not_reuse_its_parent_cache(monkeypatch):
    board = make_board(black=((1, 1), (2, 1)))
    bot = HeuristicMinimaxBot(
        Player.BLACK, board_size=5, enable_diagnostics=True
    )
    original_score = bot._score_tactical_result
    original_group = Board._group_and_liberties
    caches = []
    parent_calls = []
    fail_on_second = True

    def tracked_group(self, x, y):
        if self is board:
            parent_calls.append((x, y))
        return original_group(self, x, y)

    def controlled_score(
        board, player, move, child, captured, *, parent_group_cache=None
    ):
        caches.append(parent_group_cache)
        result = original_score(
            board,
            player,
            move,
            child,
            captured,
            parent_group_cache=parent_group_cache,
        )
        if fail_on_second and move == (3, 1):
            raise RuntimeError("second candidate failed")
        return result

    monkeypatch.setattr(Board, "_group_and_liberties", tracked_group)
    monkeypatch.setattr(bot, "_score_tactical_result", controlled_score)

    with pytest.raises(RuntimeError, match="second candidate failed"):
        bot._prepare_ordered_moves(
            board, Player.BLACK, [(0, 1), (3, 1)]
        )

    assert bot._diagnostic_parent_groups is None
    fail_on_second = False

    prepared = bot._prepare_ordered_moves(
        board, Player.BLACK, [(0, 1), (3, 1)]
    )

    assert len(prepared) == 2
    assert len(caches) == 4
    assert caches[0] is caches[1]
    assert caches[2] is caches[3]
    assert caches[0] is not caches[2]
    assert parent_calls == [(1, 1), (1, 1)]
    assert bot._diagnostic_parent_groups is None

def test_no_capture_avoids_repeated_friendly_collection(monkeypatch):
    board = Board(5)
    move = (2, 2)
    child, captured = board.simulate_move(Player.BLACK, *move)
    assert child is not None
    assert captured == []

    parent_grid = [row[:] for row in board.grid]
    child_grid = [row[:] for row in child.grid]
    original_get = Board.get
    parent_reads = []

    def tracked_get(self, x, y):
        if self is board:
            parent_reads.append((x, y))
        return original_get(self, x, y)

    # Exclude simulation work from the scorer observation.
    monkeypatch.setattr(Board, "get", tracked_get)

    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)
    result = bot._score_tactical_result(
        board, Player.BLACK, move, child, captured
    )

    assert result == TacticalMoveScore(
        center_preference=TACTICAL_CENTER_WEIGHT,
    )
    assert result.total == 1.0

    neighbors = set(board._neighbors(*move))
    assert set(parent_reads) == neighbors
    assert len(parent_reads) == 8
    assert all(parent_reads.count(point) == 2 for point in neighbors)

    assert board.grid == parent_grid
    assert child.grid == child_grid
    assert captured == []


def test_capture_keeps_remote_friendly_rescue_golden_score():
    board = make_atari_board(defensive_capture=True)
    move = (1, 3)
    child, captured = board.simulate_move(Player.BLACK, *move)
    assert child is not None
    assert set(captured) == {(1, 2)}
    assert (2, 2) not in board._neighbors(*move)

    parent_grid = [row[:] for row in board.grid]
    child_grid = [row[:] for row in child.grid]
    captured_before = list(captured)

    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)
    result = bot._score_tactical_result(
        board, Player.BLACK, move, child, captured
    )

    assert result == TacticalMoveScore(
        capture=TACTICAL_CAPTURE_WEIGHT,
        atari_defense=TACTICAL_ATARI_DEFENSE_WEIGHT,
        center_preference=0.5 * TACTICAL_CENTER_WEIGHT,
    )
    assert result.total == 220.5

    assert board.grid == parent_grid
    assert child.grid == child_grid
    assert captured == captured_before

@pytest.mark.parametrize("player", [Player.BLACK, Player.WHITE])
def test_high_liberty_enemy_skips_child_analysis(monkeypatch, player):
    enemy = ((1, 2), (1, 1), (2, 1))
    board = (
        make_board(white=enemy)
        if player is Player.BLACK
        else make_board(black=enemy)
    )
    move = (2, 2)

    _, old_liberties = board._group_and_liberties(1, 1)
    assert len(old_liberties) == 7

    child, captured = board.simulate_move(player, *move)
    assert child is not None
    assert captured == []

    original_group = Board._group_and_liberties
    child_starts = []

    def tracked_group(self, x, y):
        if self is child:
            child_starts.append((x, y))
        return original_group(self, x, y)

    # Install after simulation to count scorer traversals only.
    monkeypatch.setattr(Board, "_group_and_liberties", tracked_group)

    bot = HeuristicMinimaxBot(player, board_size=5)
    result = bot._score_tactical_result(
        board, player, move, child, captured
    )

    assert result == TacticalMoveScore(
        center_preference=TACTICAL_CENTER_WEIGHT,
    )
    assert result.total == 1.0

    # Only the newly placed friendly group needs child analysis.
    assert child_starts == [move]


def test_two_liberty_enemy_keeps_child_validation_and_single_reward(
    monkeypatch,
):
    board = make_board(
        black=((0, 2), (0, 1), (1, 0), (2, 0), (3, 1)),
        white=((1, 2), (1, 1), (2, 1)),
    )
    move = (2, 2)

    _, old_liberties = board._group_and_liberties(1, 1)
    assert old_liberties == {(2, 2), (1, 3)}

    child, captured = board.simulate_move(Player.BLACK, *move)
    assert child is not None
    assert captured == []

    original_group = Board._group_and_liberties
    child_starts = []

    def tracked_group(self, x, y):
        if self is child:
            child_starts.append((x, y))
        return original_group(self, x, y)

    monkeypatch.setattr(Board, "_group_and_liberties", tracked_group)

    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)
    result = bot._score_tactical_result(
        board, Player.BLACK, move, child, captured
    )

    assert result == TacticalMoveScore(
        create_atari=TACTICAL_CREATE_ATARI_WEIGHT,
        center_preference=TACTICAL_CENTER_WEIGHT,
    )
    assert result.total == 41.0

    # Two neighboring enemy stones belong to one original group.
    assert child_starts == [move, (1, 1)]


def test_capture_opens_liberties_without_false_new_atari():
    board = make_capture_board()
    move = (2, 2)

    _, old_liberties = board._group_and_liberties(2, 1)
    assert old_liberties == {move}

    child, captured = board.simulate_move(Player.BLACK, *move)
    assert child is not None
    assert set(captured) == {(2, 1)}
    assert child.get(2, 1) == 0

    _, new_liberties = child._group_and_liberties(*move)
    assert new_liberties == {(1, 2), (3, 2), (2, 1), (2, 3)}

    bot = HeuristicMinimaxBot(Player.BLACK, board_size=5)
    result = bot._score_tactical_result(
        board, Player.BLACK, move, child, captured
    )

    assert result == TacticalMoveScore(
        capture=TACTICAL_CAPTURE_WEIGHT,
        center_preference=TACTICAL_CENTER_WEIGHT,
    )
    assert result.total == 101.0