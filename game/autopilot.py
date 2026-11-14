"""Demo autopilot. Nothing in here is drawn.

The snake chases orbs the way a player does: the tongue / scent dots point
along the head-to-orb vector, and that dominant axis is the preferred
approach. An A* search on the grid finds a short route that avoids blocks
and the body (the tail is allowed to move out of the way). Before committing
to a meal, a flood fill — and, in tighter space, a second search back to the
tail — rejects routes that would trap the snake. Between orbs the tie-break
changes slightly so the lines are not identical every time.
"""

from collections import deque
import heapq
import random

from . import settings

# Stop the open-space flood once this many cells are reachable. Anything
# that hits the cap is roomy enough that eating cannot box the snake in.
_FLOOD_OPEN = 700
_MAX_EXPANSIONS = 20000
_CARDINALS = ((1, 0), (-1, 0), (0, 1), (0, -1))


def scent_direction(head: tuple[int, int], orb: tuple[int, int]) -> tuple[int, int] | None:
    """Cardinal axis the tongue is pointing along.

    ``renderer.draw_scent_pulse`` aims the tongue from the head-cell center
    at the orb-cell center. Those centers are one cell-size apart per grid
    step, so the dominant axis of that vector is the dominant axis of the
    cell delta.
    """
    dx = orb[0] - head[0]
    dy = orb[1] - head[1]
    if dx == 0 and dy == 0:
        return None
    if abs(dx) >= abs(dy):
        return (1 if dx > 0 else -1, 0)
    return (0, 1 if dy > 0 else -1)


def _opposite(direction: tuple[int, int]) -> tuple[int, int]:
    return (-direction[0], -direction[1])


def _manhattan(a: tuple[int, int], b: tuple[int, int]) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def _step_direction(path: list[tuple[int, int]]) -> tuple[int, int] | None:
    if len(path) < 2:
        return None
    direction = (path[1][0] - path[0][0], path[1][1] - path[0][1])
    if abs(direction[0]) + abs(direction[1]) != 1:
        return None
    return direction


def _incoming(path: list[tuple[int, int]]) -> tuple[int, int]:
    if len(path) < 2:
        return (1, 0)
    return (path[-1][0] - path[-2][0], path[-1][1] - path[-2][1])


def _phase_step(
    cell: tuple[int, int],
    move: tuple[int, int],
    goal: tuple[int, int],
    primary_horizontal: bool,
) -> int:
    """1 when this step takes the cross axis before the preferred axis is done.

    Shortest paths all cover the same distance. Penalizing early cross-axis
    steps makes the snake finish one axis first (a single turn) instead of
    stair-stepping. Which axis is preferred flips occasionally per orb.
    """
    if primary_horizontal:
        remaining = abs(goal[0] - cell[0])
        moving_secondary = move[0] == 0
    else:
        remaining = abs(goal[1] - cell[1])
        moving_secondary = move[1] == 0
    if remaining > 0 and moving_secondary:
        return 1
    return 0


def _apply_step(body: deque, growth: int, cell: tuple[int, int], eat_cell: tuple[int, int] | None) -> int | None:
    """One grid step, matching ``Snake.step`` then a possible eat. Mutates ``body``."""
    tail = body[-1]
    if cell in body and not (growth <= 0 and cell == tail):
        return None
    body.appendleft(cell)
    if growth > 0:
        growth -= 1
    else:
        body.pop()
    if eat_cell is not None and cell == eat_cell:
        growth += 1
    return growth


def project_step(snake, direction: tuple[int, int], obstacles: set, orb: tuple[int, int]):
    """Return ``(body, growth, cell)`` after one step, or None if it dies."""
    cell = (snake.head[0] + direction[0], snake.head[1] + direction[1])
    if cell in obstacles:
        return None
    body = deque(snake.body)
    growth = _apply_step(body, snake.growth_pending, cell, orb)
    if growth is None:
        return None
    return body, growth, cell


def simulate_path(snake, path: list[tuple[int, int]], obstacles: set, orb: tuple[int, int]):
    """Follow ``path`` (index 0 is the current head). None if any step dies."""
    body = deque(snake.body)
    growth = snake.growth_pending
    for cell in path[1:]:
        if cell in obstacles:
            return None
        growth = _apply_step(body, growth, cell, orb)
        if growth is None:
            return None
    return body, growth


def flood_space(body, growth: int, obstacles: set, generated: set, limit: int = _FLOOD_OPEN) -> int:
    """How much of the local world the head can still reach, tail included when it will move."""
    occupied = set(body)
    if growth <= 0 and len(body) > 1:
        occupied.discard(body[-1])
    origin = body[0]
    chunk = settings.CHUNK_SIZE
    seen = {origin}
    queue = deque([origin])
    count = 0
    while queue:
        cell = queue.popleft()
        count += 1
        if count >= limit:
            return limit
        col, row = cell
        for dc, dr in _CARDINALS:
            nxt = (col + dc, row + dr)
            if nxt in seen or nxt in occupied or nxt in obstacles:
                continue
            if (nxt[0] // chunk, nxt[1] // chunk) not in generated:
                continue
            seen.add(nxt)
            queue.append(nxt)
    return count


class _Snapshot:
    def __init__(self, body, growth: int, direction: tuple[int, int]):
        self.body = body
        self.growth_pending = growth
        self.direction = direction

    @property
    def head(self) -> tuple[int, int]:
        return self.body[0]


def find_path(
    snake,
    goal: tuple[int, int],
    obstacles: set,
    generated: set,
    primary_horizontal: bool,
) -> list[tuple[int, int]] | None:
    """A* to ``goal``.

    Step count is the real cost (Manhattan is the heuristic). Fewest turns
    wins ties, then the scent / axis preference, so the route is a couple of
    straight runs instead of a staircase. Body cells block the path until
    the tail has had time to leave them.
    """
    start = snake.head
    if start == goal:
        return [start]

    body = list(snake.body)
    body_index = {cell: index for index, cell in enumerate(body)}
    length = len(body)
    growth = snake.growth_pending
    chunk = settings.CHUNK_SIZE

    cols = [start[0], goal[0]]
    rows = [start[1], goal[1]]
    for col, row in body:
        cols.append(col)
        rows.append(row)
    pad = 22
    min_c, max_c = min(cols) - pad, max(cols) + pad
    min_r, max_r = min(rows) - pad, max(rows) + pad

    def occupied(cell: tuple[int, int], steps: int) -> bool:
        index = body_index.get(cell)
        if index is None:
            return False
        pops = steps - min(steps, growth)
        return pops <= (length - 1 - index)

    parent: dict[tuple[int, int], tuple[int, int]] = {}
    best: dict[tuple[int, int], tuple[int, int, int]] = {start: (0, 0, 0)}
    closed: set[tuple[int, int]] = set()
    sequence = 0
    heap = [(_manhattan(start, goal), 0, 0, 0, sequence, start, snake.direction)]
    expansions = 0

    while heap:
        _, steps, turns, phase, _, cell, facing = heapq.heappop(heap)
        if cell in closed:
            continue
        if best.get(cell) != (steps, turns, phase):
            continue
        if cell == goal and steps > 0:
            return _reconstruct(parent, goal)
        closed.add(cell)
        expansions += 1
        if expansions > _MAX_EXPANSIONS:
            return None
        col, row = cell
        for move in _CARDINALS:
            nxt = (col + move[0], row + move[1])
            if nxt in closed:
                continue
            nc, nr = nxt
            if nc < min_c or nc > max_c or nr < min_r or nr > max_r:
                continue
            if (nc // chunk, nr // chunk) not in generated:
                continue
            nsteps = steps + 1
            if nxt in obstacles or occupied(nxt, nsteps):
                continue
            nturns = turns + (0 if move == facing else 1)
            nphase = phase + _phase_step(cell, move, goal, primary_horizontal)
            candidate = (nsteps, nturns, nphase)
            previous = best.get(nxt)
            if previous is not None and previous <= candidate:
                continue
            best[nxt] = candidate
            parent[nxt] = cell
            sequence += 1
            estimate = nsteps + abs(goal[0] - nc) + abs(goal[1] - nr)
            heapq.heappush(heap, (estimate, nsteps, nturns, nphase, sequence, nxt, move))
    return None


def _reconstruct(parent: dict, goal: tuple[int, int]) -> list[tuple[int, int]]:
    path = [goal]
    seen = {goal}
    while path[-1] in parent:
        previous = parent[path[-1]]
        if previous in seen:
            break
        seen.add(previous)
        path.append(previous)
    path.reverse()
    return path


class Autopilot:
    def __init__(self) -> None:
        self.rng = random.Random()
        self.rejected = 0
        self.reset(None)

    def reset(self, seed: int | None) -> None:
        if seed is not None:
            self.rng.seed(seed ^ 0x5A11)
        self._orb: tuple[int, int] | None = None
        self._prefer_cross = False
        self._detour_dir: tuple[int, int] | None = None
        self._detour_left = 0
        self._calm_steps = 0

    def choose(self, snake, obstacles: set, orb: tuple[int, int], generated: set) -> tuple[int, int]:
        self._sync_orb(orb)
        detour = self._continue_detour(snake, obstacles, generated, orb)
        if detour is not None:
            return detour

        attempts = (True, False) if self._prefer_cross else (True,)
        for use_personality in attempts:
            path = self._route(snake, obstacles, generated, orb, use_personality)
            step = _step_direction(path) if path else None
            if step is None:
                continue
            if self._path_is_safe(snake, path, obstacles, generated, orb):
                if use_personality:
                    self._maybe_arm_detour(snake, obstacles, generated, orb)
                return step

        tail_path = self._route(snake, obstacles, generated, snake.body[-1], False)
        tail_step = _step_direction(tail_path) if tail_path else None
        if tail_step is not None and project_step(snake, tail_step, obstacles, orb) is not None:
            return tail_step
        return self._safest(snake, obstacles, generated, orb)

    def _sync_orb(self, orb: tuple[int, int]) -> None:
        if orb == self._orb:
            return
        self._orb = orb
        self._detour_left = 0
        # Most chases follow the tongue's stronger axis. Sometimes the other
        # street is taken first, which is the same length and looks less scripted.
        self._prefer_cross = self.rng.random() < 0.22

    def _route(self, snake, obstacles, generated, goal, use_personality: bool):
        dx = goal[0] - snake.head[0]
        dy = goal[1] - snake.head[1]
        primary_horizontal = abs(dx) >= abs(dy)
        if use_personality and self._prefer_cross and dx != 0 and dy != 0:
            primary_horizontal = not primary_horizontal
        return find_path(snake, goal, obstacles, generated, primary_horizontal)

    def _path_is_safe(self, snake, path, obstacles, generated, orb) -> bool:
        projected = simulate_path(snake, path, obstacles, orb)
        if projected is None:
            self.rejected += 1
            return False
        body, growth = projected
        if flood_space(body, growth, obstacles, generated) >= _FLOOD_OPEN:
            return True
        escape = find_path(
            _Snapshot(body, growth, _incoming(path)),
            body[-1],
            obstacles,
            generated,
            primary_horizontal=True,
        )
        if escape is not None and (len(escape) >= 2 or body[0] == body[-1]):
            return True
        self.rejected += 1
        return False

    def _continue_detour(self, snake, obstacles, generated, orb):
        if self._detour_left <= 0 or self._detour_dir is None:
            return None
        direction = self._detour_dir
        if direction == _opposite(snake.direction):
            self._detour_left = 0
            return None
        projected = project_step(snake, direction, obstacles, orb)
        if projected is None:
            self._detour_left = 0
            return None
        body, growth, _ = projected
        if flood_space(body, growth, obstacles, generated) < _FLOOD_OPEN:
            self._detour_left = 0
            return None
        self._detour_left -= 1
        return direction

    def _maybe_arm_detour(self, snake, obstacles, generated, orb) -> None:
        """A short sideways drift in open space, so the line isn't ruler-straight."""
        if len(snake.body) > 56:
            return
        if _manhattan(snake.head, orb) < 14:
            return
        self._calm_steps += 1
        if self._calm_steps < 14:
            return
        if self.rng.random() > 0.045:
            return
        if flood_space(snake.body, snake.growth_pending, obstacles, generated) < _FLOOD_OPEN:
            return
        scent = scent_direction(snake.head, orb)
        if scent is None:
            return
        side = (-scent[1], scent[0])
        options = [side, _opposite(side)]
        self.rng.shuffle(options)
        for direction in options:
            if direction == _opposite(snake.direction):
                continue
            projected = project_step(snake, direction, obstacles, orb)
            if projected is None:
                continue
            body, growth, _ = projected
            if flood_space(body, growth, obstacles, generated) < _FLOOD_OPEN:
                continue
            self._detour_dir = direction
            self._detour_left = self.rng.randint(2, 4)
            self._calm_steps = 0
            return

    def _safest(self, snake, obstacles, generated, orb) -> tuple[int, int]:
        scent = scent_direction(snake.head, orb)
        best_dir = snake.direction
        best_key = (-1, 0, 0)
        straight = snake.direction
        blocked = _opposite(straight) if len(snake.body) > 1 else None
        for direction in _CARDINALS:
            if direction == blocked:
                continue
            projected = project_step(snake, direction, obstacles, orb)
            if projected is None:
                continue
            body, growth, _ = projected
            space = flood_space(body, growth, obstacles, generated, limit=500)
            key = (space, 1 if direction == straight else 0, 1 if direction == scent else 0)
            if key > best_key:
                best_key = key
                best_dir = direction
        return best_dir
