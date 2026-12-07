from __future__ import annotations
import math
import random
import pytest
import time
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import List, Tuple
from core.board import Board, Player

ParentGroupInfo = tuple[
    frozenset[Tuple[int, int]],
    frozenset[Tuple[int, int]],
]
ParentGroupCache = dict[Tuple[int, int], ParentGroupInfo]

TACTICAL_CAPTURE_WEIGHT = 100.0
TACTICAL_ATARI_DEFENSE_WEIGHT = 120.0
TACTICAL_CREATE_ATARI_WEIGHT = 40.0
TACTICAL_LIBERTY_WEIGHT = 5.0
TACTICAL_LIBERTY_GAIN_CAP = 3
TACTICAL_CONNECTION_WEIGHT = 10.0
TACTICAL_CENTER_WEIGHT = 1.0
TACTICAL_SELF_ATARI_PENALTY = 80.0
INTERNAL_CANDIDATE_LIMIT = 15


@dataclass(frozen=True)
class TacticalMoveScore:
    capture: float = 0.0
    atari_defense: float = 0.0
    create_atari: float = 0.0
    liberty_improvement: float = 0.0
    connection: float = 0.0
    center_preference: float = 0.0
    self_atari_penalty: float = 0.0

    @property
    def total(self) -> float:
        return (
            self.capture
            + self.atari_defense
            + self.create_atari
            + self.liberty_improvement
            + self.connection
            + self.center_preference
            - self.self_atari_penalty
        )

@dataclass(frozen=True)
class OrderedMove:
    move: Tuple[int, int]
    child: Board
    score: TacticalMoveScore

    @property
    def is_defensive(self) -> bool:
        return self.score.atari_defense > 0.0

@dataclass
class SearchStats:
    depth: int = 0
    nodes_visited: int = 0
    leaf_nodes_evaluated: int = 0
    cutoffs: int = 0
    elapsed_ms: float = 0.0

@dataclass
class CandidateFunnel:
    preparation_calls: int = 0
    generated_candidates: int = 0
    unique_candidates: int = 0
    simulated_candidates: int = 0
    illegal_candidates: int = 0
    legal_candidates: int = 0
    scored_candidates: int = 0
    selected_candidates: int = 0
    explored_candidates: int = 0
    excluded_by_limit: int = 0
    skipped_by_cutoff: int = 0


@dataclass
class SearchDiagnostics:
    root: CandidateFunnel = field(default_factory=CandidateFunnel)
    internal: CandidateFunnel = field(default_factory=CandidateFunnel)
    max_cutoff_positions: dict[int, int] = field(default_factory=dict)
    min_cutoff_positions: dict[int, int] = field(default_factory=dict)
    max_skipped_by_cutoff: int = 0
    min_skipped_by_cutoff: int = 0
    parent_group_traversals: int = 0
    child_group_traversals: int = 0
    unique_parent_groups: int = 0
    repeated_parent_group_traversals: int = 0

    def validate(self, stats: SearchStats) -> None:
        """Validate accounting after a successful complete select_move."""
        for name, funnel in (("root", self.root), ("internal", self.internal)):
            if any(
                type(value) is not int or value < 0
                for value in vars(funnel).values()
            ):
                raise ValueError(f"Invalid {name} diagnostic counters.")

            if not (
                funnel.generated_candidates >= funnel.unique_candidates
                and funnel.unique_candidates == funnel.simulated_candidates
                and funnel.simulated_candidates
                == funnel.legal_candidates + funnel.illegal_candidates
                and funnel.legal_candidates == funnel.scored_candidates
                and funnel.scored_candidates
                == funnel.selected_candidates + funnel.excluded_by_limit
                and funnel.selected_candidates
                == funnel.explored_candidates + funnel.skipped_by_cutoff
                and funnel.scored_candidates - funnel.explored_candidates
                == funnel.excluded_by_limit + funnel.skipped_by_cutoff
            ):
                raise ValueError(f"Inconsistent {name} candidate funnel.")

        if self.root.excluded_by_limit or self.root.skipped_by_cutoff:
            raise ValueError("Root search must not limit or skip candidates.")

        if (
            self.root.explored_candidates + self.internal.explored_candidates
            != stats.nodes_visited
        ):
            raise ValueError("Explored candidates do not match visited nodes.")

        for histogram in (
            self.max_cutoff_positions,
            self.min_cutoff_positions,
        ):
            if any(
                type(position) is not int
                or position < 1
                or type(count) is not int
                or count < 1
                for position, count in histogram.items()
            ):
                raise ValueError("Invalid cutoff histogram.")

        if (
            sum(self.max_cutoff_positions.values())
            + sum(self.min_cutoff_positions.values())
            != stats.cutoffs
        ):
            raise ValueError("Cutoff histograms do not match SearchStats.")

        group_and_skip_counts = (
            self.parent_group_traversals,
            self.child_group_traversals,
            self.unique_parent_groups,
            self.repeated_parent_group_traversals,
            self.max_skipped_by_cutoff,
            self.min_skipped_by_cutoff,
        )
        if any(type(value) is not int or value < 0 for value in group_and_skip_counts):
            raise ValueError("Invalid group or cutoff-skip counters.")

        if (
            self.parent_group_traversals
            != self.unique_parent_groups + self.repeated_parent_group_traversals
        ):
            raise ValueError("Inconsistent parent-group accounting.")

        if (
            self.max_skipped_by_cutoff + self.min_skipped_by_cutoff
            != self.internal.skipped_by_cutoff
        ):
            raise ValueError("Inconsistent MAX/MIN skipped-candidate accounting.")


class HeuristicMinimaxBot:
    def __init__(
        self,
        color: Player,
        board_size: int = 9,
        depth: int | None = None,
        *,
        enable_diagnostics: bool = False,
    ):
        self.color = color
        self.board_size = board_size
        self.depth = depth if depth is not None else 2
        self.resign_threshold = -30.0
        self._search_stats = SearchStats(depth=self.depth)
        self._diagnostics_enabled = enable_diagnostics
        self._search_diagnostics = (
            SearchDiagnostics() if enable_diagnostics else None
        )
        self._diagnostic_parent_groups: set[Tuple[int, int]] | None = None

    def get_search_stats(self) -> SearchStats:
        """Return an independent snapshot of the latest search statistics."""
        return replace(self._search_stats)

    def get_search_diagnostics(self) -> SearchDiagnostics | None:
        """Return an independent snapshot, or None when disabled."""
        return deepcopy(self._search_diagnostics)

    def select_move(
        self,
        board: Board,
        legal_moves: List[Tuple[int, int]],
        previous_board: Board | None = None,
    ) -> Tuple[int, int] | str | None:
        started_at = time.perf_counter()
        self._search_stats = SearchStats(depth=self.depth)
        self._search_diagnostics = (
            SearchDiagnostics() if self._diagnostics_enabled else None
        )
        self._diagnostic_parent_groups = None

        try:
            if not legal_moves:
                return None

            candidates = self._prepare_ordered_moves(
                board,
                self.color,
                legal_moves,
                previous_board,
                is_root=True,
            )

            best_score = -math.inf
            best_moves: List[Tuple[int, int]] = []
            diagnostics = self._search_diagnostics

            for candidate in candidates:
                if diagnostics is not None:
                    diagnostics.root.explored_candidates += 1

                score = self._minimax(
                    board=candidate.child,
                    depth=max(0, self.depth - 1),
                    maximizing=False,
                    max_player=self.color,
                    alpha=-math.inf,
                    beta=math.inf,
                    previous_board=board,
                )

                if score > best_score + 1e-6:
                    best_score = score
                    best_moves = [candidate.move]

                elif abs(score - best_score) <= 1e-6:
                    best_moves.append(candidate.move)

            if not best_moves:
                return None

            if best_score < self.resign_threshold:
                return "RESIGN"

            return random.choice(best_moves)
        finally:
            self._search_stats.elapsed_ms = (
                time.perf_counter() - started_at
            ) * 1000.0


    # ======================
    # MINIMAX + ALPHA-BETA
    # ======================

    def _minimax(
        self,
        board: Board,
        depth: int,
        maximizing: bool,
        max_player: Player,
        alpha: float,
        beta: float,
        previous_board: Board | None = None,
    ) -> float:
        self._search_stats.nodes_visited += 1

        if depth <= 0:
            self._search_stats.leaf_nodes_evaluated += 1
            return self._evaluate(board, max_player)

        current_player = (
            max_player if maximizing
            else max_player.opposite
        )

        candidates = self._generate_ordered_moves(
            board,
            current_player,
            previous_board,
        )

        if not candidates:
            self._search_stats.leaf_nodes_evaluated += 1
            return self._evaluate(board, max_player)

        value = -math.inf if maximizing else math.inf
        diagnostics = self._search_diagnostics
        explored_here = 0

        for candidate in candidates:
            if diagnostics is not None:
                diagnostics.internal.explored_candidates += 1
                explored_here += 1

            score = self._minimax(
                board=candidate.child,
                depth=depth - 1,
                maximizing=not maximizing,
                max_player=max_player,
                alpha=alpha,
                beta=beta,
                previous_board=board,
            )

            if maximizing:
                value = max(value, score)
                alpha = max(alpha, value)
            else:
                value = min(value, score)
                beta = min(beta, value)

            if beta <= alpha:
                self._search_stats.cutoffs += 1

                if diagnostics is not None:
                    skipped = len(candidates) - explored_here
                    diagnostics.internal.skipped_by_cutoff += skipped

                    if maximizing:
                        histogram = diagnostics.max_cutoff_positions
                        diagnostics.max_skipped_by_cutoff += skipped
                    else:
                        histogram = diagnostics.min_cutoff_positions
                        diagnostics.min_skipped_by_cutoff += skipped

                    histogram[explored_here] = (
                        histogram.get(explored_here, 0) + 1
                    )

                break

        return value

    # ======================
    # MOVE GENERATION
    # ======================

    def _generate_legal_moves(
        self,
        board: Board,
        player: Player,
        previous_board: Board | None = None,
    ) -> List[Tuple[int, int]]:
        """Return coordinates through the shared preparation pipeline."""
        return [
            candidate.move
            for candidate in self._generate_ordered_moves(
                board,
                player,
                previous_board,
            )
        ]

    def _internal_candidate_coordinates(
        self,
        board: Board,
        player: Player,
    ) -> List[Tuple[int, int]]:
        """Preserve adjacency coverage and add Atari liberties."""
        empty_points = []
        adjacent_points = set()
        tactical_points = set()
        visited = set()

        for y in range(board.size):
            for x in range(board.size):
                point = (x, y)
                value = board.get(x, y)

                if value == 0:
                    empty_points.append(point)

                    if any(
                        board.get(nx, ny) == player.value
                        for nx, ny in board._neighbors(x, y)
                    ):
                        adjacent_points.add(point)

                elif point not in visited:
                    group, liberties = board._group_and_liberties(x, y)
                    visited.update(group)

                    if len(liberties) == 1:
                        tactical_points.update(liberties)

        base_points = (
            set(empty_points)
            if len(adjacent_points) < 12
            else adjacent_points
        )

        return sorted(
            base_points | tactical_points,
            key=lambda move: (move[1], move[0]),
        )

    def _prepare_ordered_moves(
        self,
        board: Board,
        player: Player,
        moves: List[Tuple[int, int]],
        previous_board: Board | None = None,
        limit: int | None = None,
        *,
        is_root: bool = False,
    ) -> List[OrderedMove]:
        """Prepare candidates with preparation-local parent-group reuse."""
        if limit is not None and limit <= 0:
            raise ValueError("Candidate limit must be positive.")

        diagnostics = self._search_diagnostics
        funnel = None
        previous_groups = self._diagnostic_parent_groups

        if diagnostics is not None:
            funnel = diagnostics.root if is_root else diagnostics.internal
            funnel.preparation_calls += 1
            funnel.generated_candidates += len(moves)
            self._diagnostic_parent_groups = set()

        try:
            unique_moves = sorted(
                set(moves),
                key=lambda move: (move[1], move[0]),
            )
            if funnel is not None:
                funnel.unique_candidates += len(unique_moves)

            candidates = []
            parent_group_cache: ParentGroupCache = {}

            for x, y in unique_moves:
                if funnel is not None:
                    funnel.simulated_candidates += 1

                child, captured = board.simulate_move(
                    player,
                    x,
                    y,
                    previous_board,
                )
                if child is None:
                    if funnel is not None:
                        funnel.illegal_candidates += 1
                    continue

                if funnel is not None:
                    funnel.legal_candidates += 1

                move = (x, y)
                tactical_score = self._score_tactical_result(
                    board,
                    player,
                    move,
                    child,
                    captured,
                    parent_group_cache=parent_group_cache,
                )
                if funnel is not None:
                    funnel.scored_candidates += 1

                candidates.append(
                    OrderedMove(
                        move=move,
                        child=child,
                        score=tactical_score,
                    )
                )

            candidates.sort(
                key=lambda candidate: (
                    not candidate.is_defensive,
                    -candidate.score.total,
                    candidate.move[1],
                    candidate.move[0],
                )
            )

            selected = (
                candidates[:limit] if limit is not None else candidates
            )

            if funnel is not None:
                funnel.selected_candidates += len(selected)
                funnel.excluded_by_limit += len(candidates) - len(selected)

            return selected
        finally:
            if diagnostics is not None:
                self._diagnostic_parent_groups = previous_groups

    def _generate_ordered_moves(
        self,
        board: Board,
        player: Player,
        previous_board: Board | None = None,
    ) -> List[OrderedMove]:
        """Prepare internal candidates with the existing limit."""
        return self._prepare_ordered_moves(
            board,
            player,
            self._internal_candidate_coordinates(board, player),
            previous_board,
            limit=INTERNAL_CANDIDATE_LIMIT,
        )


    # ======================
    # INDEPENDENT TACTICAL SCORING
    # ======================

    def _score_tactical_move(
        self,
        board: Board,
        player: Player,
        move: Tuple[int, int],
        previous_board: Board | None = None,
    ) -> TacticalMoveScore | None:
        """Score one candidate; return None when the move is illegal."""
        x, y = move
        next_board, captured = board.simulate_move(
            player,
            x,
            y,
            previous_board,
        )

        if next_board is None:
            return None

        return self._score_tactical_result(
            board,
            player,
            move,
            next_board,
            captured,
        )

    def _score_tactical_result(
        self,
        board: Board,
        player: Player,
        move: Tuple[int, int],
        next_board: Board,
        captured: List[Tuple[int, int]],
        *,
        parent_group_cache: ParentGroupCache | None = None,
    ) -> TacticalMoveScore:
        """Score a trusted legal simulation result without simulating again.

        next_board and captured must come from Board.simulate_move for
        exactly this board, player, move, and the intended Ko history.
        This helper does not validate the supplied simulation result.

        A supplied parent_group_cache belongs to one preparation for
        this exact unchanged parent board. Standalone callers omit it.
        """
        x, y = move
        captured_points = set(captured)
        move_neighbors = set(board._neighbors(x, y))

        before_cache = (
            {} if parent_group_cache is None else parent_group_cache
        )
        after_cache = {}

        tracked_parent_groups = self._diagnostic_parent_groups
        diagnostics = (
            self._search_diagnostics
            if tracked_parent_groups is not None
            else None
        )

        def group_info(position, point, cache):
            if point not in cache:
                group, liberties = position._group_and_liberties(*point)

                if diagnostics is not None:
                    if position is board:
                        diagnostics.parent_group_traversals += 1
                        group_key = min(group)

                        if group_key in tracked_parent_groups:
                            diagnostics.repeated_parent_group_traversals += 1
                        else:
                            tracked_parent_groups.add(group_key)
                            diagnostics.unique_parent_groups += 1
                    else:
                        diagnostics.child_group_traversals += 1

                if position is board and parent_group_cache is not None:
                    info = (frozenset(group), frozenset(liberties))
                else:
                    info = (group, liberties)

                for stone in group:
                    cache[stone] = info

            return cache[point]

        def original_groups(points, color):
            groups = []
            seen = set()

            for point in sorted(points):
                if point in seen or board.get(*point) != color.value:
                    continue

                group, liberties = group_info(
                    board, point, before_cache
                )
                seen.update(group)
                groups.append((group, liberties))

            return groups

        adjacent_friendly = original_groups(move_neighbors, player)

        if captured_points:
            affected_points = set(move_neighbors)
            for cx, cy in captured_points:
                affected_points.update(board._neighbors(cx, cy))

            affected_friendly = original_groups(affected_points, player)
        else:
            affected_friendly = adjacent_friendly

        adjacent_enemy = original_groups(
            move_neighbors, player.opposite
        )

        move_group, move_liberties = group_info(
            next_board, move, after_cache
        )

        rescued_groups = 0
        rescued_into_move_group = False

        for group, old_liberties in affected_friendly:
            if len(old_liberties) != 1:
                continue

            survivor = min(
                (
                    point
                    for point in group
                    if next_board.get(*point) == player.value
                ),
                default=None,
            )
            if survivor is None:
                continue

            _, new_liberties = group_info(
                next_board, survivor, after_cache
            )
            if len(new_liberties) >= 2:
                rescued_groups += 1
                if survivor in move_group:
                    rescued_into_move_group = True

        new_atari_groups = 0

        for group, old_liberties in adjacent_enemy:
            if len(old_liberties) != 2:
                continue

            survivor = min(
                (
                    point
                    for point in group
                    if next_board.get(*point) == player.opposite.value
                ),
                default=None,
            )
            if survivor is None:
                continue

            _, new_liberties = group_info(
                next_board, survivor, after_cache
            )
            if len(new_liberties) == 1:
                new_atari_groups += 1

        liberty_gain = 0

        if adjacent_friendly and not rescued_into_move_group:
            old_unique_liberties = set()
            for _, liberties in adjacent_friendly:
                old_unique_liberties.update(liberties)

            liberty_gain = min(
                TACTICAL_LIBERTY_GAIN_CAP,
                max(
                    0,
                    len(move_liberties) - len(old_unique_liberties),
                ),
            )

        connections = max(0, len(adjacent_friendly) - 1)

        center = (board.size - 1) / 2.0
        distance = abs(x - center) + abs(y - center)
        center_preference = TACTICAL_CENTER_WEIGHT * (
            1.0 - distance / (board.size - 1)
        )

        return TacticalMoveScore(
            capture=(
                TACTICAL_CAPTURE_WEIGHT * len(captured_points)
            ),
            atari_defense=(
                TACTICAL_ATARI_DEFENSE_WEIGHT * rescued_groups
            ),
            create_atari=(
                TACTICAL_CREATE_ATARI_WEIGHT * new_atari_groups
            ),
            liberty_improvement=(
                TACTICAL_LIBERTY_WEIGHT * liberty_gain
            ),
            connection=(
                TACTICAL_CONNECTION_WEIGHT * connections
            ),
            center_preference=center_preference,
            self_atari_penalty=(
                TACTICAL_SELF_ATARI_PENALTY
                if len(move_liberties) == 1
                else 0.0
            ),
        )

    # ======================
    # HEURISTIC EVALUATION
    # ======================

    def _evaluate(self, board: Board, max_player: Player) -> float:
        size = board.size
        opp = max_player.opposite

        stone_diff = 0
        territory_diff = 0
        capture_bonus = 0
        group_penalty = 0

        visited = set()

        for y in range(size):
            for x in range(size):
                v = board.get(x, y)

                if v == 0:
                    neighbor_colors = set()
                    for nx, ny in board._neighbors(x, y):
                        nv = board.get(nx, ny)
                        if nv != 0:
                            neighbor_colors.add(nv)
                    if len(neighbor_colors) == 1:
                        if max_player.value in neighbor_colors:
                            territory_diff += 1
                        else:
                            territory_diff -= 1
                    continue

                if v == max_player.value:
                    stone_diff += 1
                else:
                    stone_diff -= 1

                if (x, y) in visited:
                    continue

                libs, group = self._group_liberty_and_group(board, x, y)
                visited |= group

                if v == max_player.value:
                    if libs == 1:
                        group_penalty -= 8
                else:
                    if libs == 1:
                        capture_bonus += 8

        return (
            1.5 * stone_diff
            + 0.6 * territory_diff
            + capture_bonus
            + group_penalty
        )

    # ======================
    # GROUP / LIBERTY UTILS
    # ======================

    def _find_atari_groups(
        self,
        board: Board,
        player: Player,
    ) -> List[set[Tuple[int, int]]]:
        atari_groups = []
        visited = set()

        for y in range(board.size):
            for x in range(board.size):
                if board.get(x, y) != player.value:
                    continue

                if (x, y) in visited:
                    continue

                liberties, group = self._group_liberty_and_group(
                    board, x, y
                )

                visited.update(group)

                if liberties == 1:
                    atari_groups.append(group)

        return atari_groups

    def _get_defensive_moves(
        self,
        board: Board,
        player: Player,
        previous_board: Board | None = None,
    ) -> List[Tuple[int, int]]:
        atari_groups = self._find_atari_groups(board, player)

        if not atari_groups:
            return []

        defensive_moves = set()

        for group in atari_groups:
            candidate_moves = set()

            # 1. Tìm khí cuối cùng của nhóm đang bị Atari
            for gx, gy in group:
                for nx, ny in board._neighbors(gx, gy):
                    if board.get(nx, ny) == 0:
                        candidate_moves.add((nx, ny))

            # 2. Tìm nước bắt quân đối phương ở gần nhóm
            for gx, gy in group:
                for nx, ny in board._neighbors(gx, gy):
                    if board.get(nx, ny) != player.opposite.value:
                        continue

                    enemy_liberties, enemy_group = (
                        self._group_liberty_and_group(board, nx, ny)
                    )

                    if enemy_liberties != 1:
                        continue

                    for ex, ey in enemy_group:
                        for lx, ly in board._neighbors(ex, ey):
                            if board.get(lx, ly) == 0:
                                candidate_moves.add((lx, ly))

            # 3. Mô phỏng để kiểm tra nước đi có thực sự cứu nhóm
            for x, y in candidate_moves:
                next_board, _ = board.simulate_move(
                    player, x, y, previous_board
                )

                if next_board is None:
                    continue

                # Nhóm gốc phải còn ít nhất một quân sống
                surviving_stones = [
                    (gx, gy)
                    for gx, gy in group
                    if next_board.get(gx, gy) == player.value
                ]

                if not surviving_stones:
                    continue

                sx, sy = surviving_stones[0]

                liberties, _ = self._group_liberty_and_group(
                    next_board, sx, sy
                )

                # Nhóm có ít nhất 2 khí sau nước đi
                if liberties >= 2:
                    defensive_moves.add((x, y))

        return sorted(defensive_moves)

    def _group_liberty(self, board: Board, x: int, y: int) -> int:
        libs, _ = self._group_liberty_and_group(board, x, y)
        return libs

    def _group_liberty_and_group(self, board: Board, x: int, y: int):
        color = board.get(x, y)
        stack = [(x, y)]
        visited = set()
        liberties = set()

        while stack:
            cx, cy = stack.pop()
            if (cx, cy) in visited:
                continue
            visited.add((cx, cy))

            for nx, ny in board._neighbors(cx, cy):
                v = board.get(nx, ny)
                if v == 0:
                    liberties.add((nx, ny))
                elif v == color:
                    stack.append((nx, ny))

        return len(liberties), visited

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