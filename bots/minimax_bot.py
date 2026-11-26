from __future__ import annotations
import math
import random
import time
from dataclasses import dataclass, replace
from typing import List, Tuple
from core.board import Board, Player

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


class HeuristicMinimaxBot:
    def __init__(self, color: Player, board_size: int = 9, depth: int | None = None):
        self.color = color
        self.board_size = board_size
        self.depth = depth if depth is not None else 2
        self.resign_threshold = -30.0
        self._search_stats = SearchStats(depth=self.depth)

    def get_search_stats(self) -> SearchStats:
        """Return an independent snapshot of the latest search statistics."""
        return replace(self._search_stats)

    def select_move(
        self,
        board: Board,
        legal_moves: List[Tuple[int, int]],
        previous_board: Board | None = None,
    ) -> Tuple[int, int] | str | None:
        started_at = time.perf_counter()
        self._search_stats = SearchStats(depth=self.depth)

        try:
            if not legal_moves:
                return None

            candidates = self._prepare_ordered_moves(
                board,
                self.color,
                legal_moves,
                previous_board,
            )

            best_score = -math.inf
            best_moves: List[Tuple[int, int]] = []

            for candidate in candidates:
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

        for candidate in candidates:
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
    ) -> List[OrderedMove]:
        """Validate, score, and order unique candidates once per call."""
        if limit is not None and limit <= 0:
            raise ValueError("Candidate limit must be positive.")

        candidates = []

        for x, y in sorted(
            set(moves),
            key=lambda move: (move[1], move[0]),
        ):
            child, captured = board.simulate_move(
                player,
                x,
                y,
                previous_board,
            )
            if child is None:
                continue

            move = (x, y)
            tactical_score = self._score_tactical_result(
                board,
                player,
                move,
                child,
                captured,
            )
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

        if limit is not None:
            return candidates[:limit]

        return candidates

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
    ) -> TacticalMoveScore:
        """Score a trusted legal simulation result without simulating again.

        next_board and captured must come from Board.simulate_move for
        exactly this board, player, move, and the intended Ko history.
        This helper does not validate the supplied simulation result.
        """
        x, y = move
        captured_points = set(captured)
        move_neighbors = set(board._neighbors(x, y))

        before_cache = {}
        after_cache = {}

        def group_info(position, point, cache):
            if point not in cache:
                group, liberties = position._group_and_liberties(*point)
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

        affected_points = set(move_neighbors)
        for cx, cy in captured_points:
            affected_points.update(board._neighbors(cx, cy))

        affected_friendly = original_groups(affected_points, player)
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
            if len(old_liberties) < 2:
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
