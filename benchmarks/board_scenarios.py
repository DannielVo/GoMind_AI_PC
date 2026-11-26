"""Fixed, legally replayed 9x9 benchmark scenarios."""

from __future__ import annotations

from dataclasses import dataclass

from core.board import Board, Player


SCENARIO_NAMES = ("empty", "opening", "midgame", "atari", "endgame")


@dataclass
class BenchmarkScenario:
    name: str
    board: Board
    current_player: Player
    previous_board: Board | None
    description: str
    moves: tuple[tuple[int, int], ...]


def legal_root_moves(
    board: Board,
    player: Player,
    previous_board: Board | None = None,
) -> list[tuple[int, int]]:
    """Match GoGame's root enumeration order and delegate all rules."""
    moves = []

    for y in range(board.size):
        for x in range(board.size):
            if board.get(x, y) != 0:
                continue

            child, _ = board.simulate_move(
                player, x, y, previous_board
            )
            if child is not None:
                moves.append((x, y))

    return moves


def validate_board(board: Board) -> None:
    """Check shape, cell values, and liberties using the existing engine."""
    if board.size != 9:
        raise ValueError("Benchmark boards must be 9x9.")

    if len(board.grid) != 9 or any(len(row) != 9 for row in board.grid):
        raise ValueError("Invalid board shape.")

    visited = set()

    for y in range(9):
        for x in range(9):
            value = board.get(x, y)

            if type(value) is not int or value not in (0, 1, 2):
                raise ValueError(f"Invalid cell value at {(x, y)}.")

            if value == 0 or (x, y) in visited:
                continue

            group, liberties = board._group_and_liberties(x, y)
            if not liberties:
                raise ValueError(f"Group without liberties at {(x, y)}.")

            visited.update(group)


def validate_scenario(scenario: BenchmarkScenario) -> list[tuple[int, int]]:
    validate_board(scenario.board)

    if not isinstance(scenario.current_player, Player):
        raise ValueError("Invalid current player.")

    if scenario.previous_board is not None:
        validate_board(scenario.previous_board)

    moves = legal_root_moves(
        scenario.board,
        scenario.current_player,
        scenario.previous_board,
    )
    if scenario.board.is_full() or not moves:
        raise ValueError(f"{scenario.name}: no playable current position.")

    return moves


def scenario_definition(scenario: BenchmarkScenario) -> dict:
    """Return a JSON-compatible definition for metadata and fingerprinting."""
    return {
        "name": scenario.name,
        "board_size": scenario.board.size,
        "board": [row[:] for row in scenario.board.grid],
        "current_player": scenario.current_player.name,
        "previous_board": (
            None
            if scenario.previous_board is None
            else [row[:] for row in scenario.previous_board.grid]
        ),
        "description": scenario.description,
        "moves": [list(move) for move in scenario.moves],
        "construction": "Alternating legal replay from an empty board.",
        "pass_streak": 0,
    }


def _replay(
    name: str,
    moves: tuple[tuple[int, int], ...],
    description: str,
    expected_counts: tuple[int, int],
) -> BenchmarkScenario:
    board = Board(9)
    previous = None
    player = Player.BLACK

    for index, (x, y) in enumerate(moves, start=1):
        child, _ = board.simulate_move(
            player, x, y, previous
        )
        if child is None:
            raise ValueError(
                f"{name}: illegal construction move {index}: "
                f"{player.name} {(x, y)}"
            )

        previous, board = board, child
        player = player.opposite

    scenario = BenchmarkScenario(
        name=name,
        board=board,
        current_player=player,
        previous_board=previous,
        description=description,
        moves=moves,
    )
    validate_scenario(scenario)

    counts = tuple(
        sum(value == color.value for row in board.grid for value in row)
        for color in (Player.BLACK, Player.WHITE)
    )
    if counts != expected_counts:
        raise ValueError(
            f"{name}: expected stones {expected_counts}, got {counts}."
        )

    return scenario


def load_scenarios() -> list[BenchmarkScenario]:
    """Build fresh boards and genuine history on every call."""
    opening = (
        (2, 2), (6, 6),
        (6, 2), (2, 6),
        (4, 3), (4, 5),
    )

    midgame = (
        (2, 2), (6, 6),
        (2, 3), (6, 5),
        (3, 2), (5, 6),
        (5, 2), (3, 6),
        (6, 2), (2, 6),
        (5, 3), (3, 5),
        (4, 3), (4, 5),
        (1, 4), (7, 4),
        (2, 4), (6, 4),
        (3, 3), (5, 5),
        (6, 1), (2, 7),
        (7, 2), (1, 6),
    )

    atari = (
        (2, 2), (1, 2),
        (0, 2), (2, 1),
        (1, 1), (3, 2),
    )

    black_points = [
        (x, y)
        for y in range(9)
        for x in range(4)
        if (x, y) not in {(1, 1), (1, 7)}
    ]
    white_points = [
        (x, y)
        for y in range(9)
        for x in range(5, 9)
        if (x, y) not in {(6, 1), (6, 7)}
    ]
    endgame = tuple(
        point
        for pair in zip(black_points, white_points, strict=True)
        for point in pair
    )

    scenarios = [
        _replay(
            "empty",
            (),
            "Empty board with the largest legal root move list.",
            (0, 0),
        ),
        _replay(
            "opening",
            opening,
            "Sparse development across several board regions.",
            (3, 3),
        ),
        _replay(
            "midgame",
            midgame,
            "Interacting groups around the central board region.",
            (12, 12),
        ),
        _replay(
            "atari",
            atari,
            "Black can escape at (2,3) or capture at (1,3).",
            (3, 3),
        ),
        _replay(
            "endgame",
            endgame,
            "Dense connected regions with a central gap and internal eyes.",
            (34, 34),
        ),
    ]

    tactical = scenarios[3]
    _, liberties = tactical.board._group_and_liberties(2, 2)
    if liberties != {(2, 3)}:
        raise ValueError("Atari scenario lost its intended single liberty.")

    for move in ((2, 3), (1, 3)):
        child, captured = tactical.board.simulate_move(
            tactical.current_player,
            *move,
            tactical.previous_board,
        )
        if child is None or child.get(2, 2) != Player.BLACK.value:
            raise ValueError(f"Invalid defensive move: {move}")

        _, rescued_liberties = child._group_and_liberties(2, 2)
        if len(rescued_liberties) < 2:
            raise ValueError(f"Move does not rescue the group: {move}")

        if move == (1, 3) and (1, 2) not in captured:
            raise ValueError("Expected tactical capture is missing.")

    opening_moves = validate_scenario(scenarios[1])
    endgame_moves = validate_scenario(scenarios[4])
    if len(endgame_moves) >= len(opening_moves):
        raise ValueError("Endgame must have fewer legal moves than opening.")

    return scenarios