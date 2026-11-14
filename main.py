"""Entry point. Uses an asyncio loop so it runs both natively and via pygbag."""

import asyncio
import random

import pygame

from game import settings, renderer
from game.autopilot import Autopilot
from game.demo import RESTART_DELAY, bench_seconds, demo_enabled_at_launch, recording_window_size
from game.snake import Snake
from game import obstacles as obstacles_mod
from game import orb as orb_mod
from game.input import (
    configure_web_display,
    direction_from_key,
    direction_from_touch,
    hide_web_splash,
    is_mobile_browser,
    web_viewport_aspect_ratio,
)


class Game:
    def __init__(self):
        pygame.init()
        self.demo = demo_enabled_at_launch()
        self.touch_controls = is_mobile_browser()
        browser_aspect = web_viewport_aspect_ratio()
        # Window size is a recording option. Leave the default viewport alone
        # unless demo mode is actually on.
        recording_size = recording_window_size() if self.demo else None
        if recording_size:
            settings.configure_fixed_window(*recording_size)
        elif browser_aspect:
            settings.configure_viewport(browser_aspect)
        pygame.display.set_caption("Free Snake Game")
        self.window = pygame.display.set_mode((settings.WINDOW_W, settings.WINDOW_H))
        configure_web_display()
        # Draw straight to the window (no low-res upscale) -- avoids the
        # jittery/nauseating look that came from scaling up a scrolling scene.
        self.internal = self.window
        self.clock = pygame.time.Clock()
        # Pygame's bundled font renders consistently in desktop and WebAssembly.
        self.font = pygame.font.Font(None, 28)
        self.title_font = pygame.font.Font(None, 54)
        self.card_font = pygame.font.Font(None, 28)
        self.splash_hidden = False
        self.autopilot = Autopilot() if self.demo else None
        self.demo_lives: list[tuple[float, int, str]] = []
        self.demo_total_time = 0.0
        self.demo_run_time = 0.0
        self.demo_restart_in = 0.0
        self.reset(start_immediately=self.demo)

    def reset(self, start_immediately: bool = False):
        start = (0, 0)
        self.snake = Snake(start)
        self.world_seed = random.randint(0, 2**31 - 1)
        self.obstacles: set[tuple[int, int]] = set()
        self.generated_chunks: set[tuple[int, int]] = set()

        # Center the camera on the spawn point, then let it dead-zone-follow from there.
        self.camera_col = start[0] - settings.VIEW_W / 2
        self.camera_row = start[1] - settings.VIEW_H / 2
        self._generate_visible_chunks()

        self.orb = orb_mod.spawn(
            set(self.snake.body) | self.obstacles,
            self.obstacles,
            self.camera_col,
            self.camera_row,
            self.snake.head,
        )
        self.score = 0
        self.game_over = False
        self.started = start_immediately
        self.time_since_move = 0.0
        self.t = 0.0
        self.joystick_active = False
        self.joystick_finger_id = None
        self.joystick_center = None
        self.joystick_position = None
        self.joystick_direction = None
        self.demo_run_time = 0.0
        self.demo_restart_in = 0.0
        if self.autopilot is not None:
            self.autopilot.reset(self.world_seed)

    def _generate_visible_chunks(self) -> None:
        # Demo looks a few extra chunks ahead so a block cannot appear under
        # a move the autopilot already committed to. The default margin is
        # what a normal game generates.
        margin = 3 if self.demo else settings.CHUNK_GEN_MARGIN
        for cx, cy in obstacles_mod.chunks_in_view(self.camera_col, self.camera_row, margin):
            if (cx, cy) in self.generated_chunks:
                continue
            self.generated_chunks.add((cx, cy))
            self.obstacles |= obstacles_mod.generate_chunk(cx, cy, self.world_seed, self.snake.body[0])

    def _update_camera(self, dt: float) -> None:
        """Dead-zone follow: only scroll once the head nears the viewport edge,
        then ease the camera back so the buffer is restored."""
        head_col, head_row = self.snake.head
        buf = settings.CAMERA_BUFFER
        target_col, target_row = self.camera_col, self.camera_row

        if head_col - target_col < buf:
            target_col = head_col - buf
        elif head_col - target_col > settings.VIEW_W - buf:
            target_col = head_col - (settings.VIEW_W - buf)

        if head_row - target_row < buf:
            target_row = head_row - buf
        elif head_row - target_row > settings.VIEW_H - buf:
            target_row = head_row - (settings.VIEW_H - buf)

        ease = min(1.0, dt * settings.CAMERA_SMOOTH)
        self.camera_col += (target_col - self.camera_col) * ease
        self.camera_row += (target_row - self.camera_row) * ease

    def handle_event(self, event: pygame.event.Event) -> bool:
        """Return False to quit."""
        if event.type == pygame.QUIT:
            return False
        if event.type == pygame.KEYDOWN:
            if event.key == pygame.K_F8:
                self._toggle_demo()
                return True
            if not self.started:
                if event.key in (pygame.K_RETURN, pygame.K_SPACE):
                    self.started = True
                return True
            if self.game_over:
                if event.key in (pygame.K_RETURN, pygame.K_SPACE):
                    self.reset(start_immediately=True)
                return True
            new_dir = direction_from_key(event.key)
            if new_dir:
                self.snake.set_direction(new_dir)
        if self.touch_controls:
            self._handle_touch_event(event)
        return True

    def _event_position(self, event: pygame.event.Event) -> tuple[float, float]:
        if event.type in (pygame.FINGERDOWN, pygame.FINGERMOTION, pygame.FINGERUP):
            return event.x * settings.INTERNAL_W, event.y * settings.INTERNAL_H
        return event.pos

    def _update_joystick(self, position: tuple[float, float]) -> None:
        if self.joystick_center is None:
            return
        self.joystick_position = position
        direction = direction_from_touch(
            position,
            self.joystick_center,
            settings.JOYSTICK_DEAD_ZONE,
            self.joystick_direction,
            settings.JOYSTICK_AXIS_LOCK,
        )
        if direction and direction != self.joystick_direction:
            if self.snake.set_touch_direction(direction):
                self.joystick_direction = direction

    def _joystick_anchor(self, position: tuple[float, float]) -> tuple[float, float]:
        inset = settings.JOYSTICK_RADIUS + settings.JOYSTICK_EDGE_MARGIN
        return (
            max(inset, min(settings.INTERNAL_W - inset, position[0])),
            max(inset, min(settings.INTERNAL_H - inset, position[1])),
        )

    def _handle_touch_event(self, event: pygame.event.Event) -> None:
        down_events = (pygame.FINGERDOWN, pygame.MOUSEBUTTONDOWN)
        motion_events = (pygame.FINGERMOTION, pygame.MOUSEMOTION)
        up_events = (pygame.FINGERUP, pygame.MOUSEBUTTONUP)

        if event.type in down_events:
            if event.type == pygame.MOUSEBUTTONDOWN and event.button != 1:
                return
            if not self.started:
                self.started = True
                return
            if self.game_over:
                self.reset(start_immediately=True)
                return

            position = self._event_position(event)
            if self.joystick_active:
                return
            self.joystick_active = True
            self.joystick_finger_id = getattr(event, "finger_id", None)
            self.joystick_center = self._joystick_anchor(position)
            self.joystick_position = self.joystick_center
            self.joystick_direction = None
            return

        if not self.joystick_active:
            return
        finger_id = getattr(event, "finger_id", None)
        if self.joystick_finger_id is not None and finger_id not in (None, self.joystick_finger_id):
            return
        if event.type in motion_events:
            self._update_joystick(self._event_position(event))
        elif event.type in up_events:
            self.joystick_active = False
            self.joystick_finger_id = None
            self.joystick_center = None
            self.joystick_position = None
            self.joystick_direction = None

    def _toggle_demo(self) -> None:
        self.demo = not self.demo
        if not self.demo:
            return
        if self.autopilot is None:
            self.autopilot = Autopilot()
        if self.game_over or not self.started:
            self.reset(start_immediately=True)
            return
        self.autopilot.reset(self.world_seed)
        # Drop any turns the player queued so the autopilot owns the next step.
        self.snake.command_direction(self.snake.direction)

    def _command_autopilot(self) -> None:
        if self.autopilot is None:
            self.autopilot = Autopilot()
            self.autopilot.reset(self.world_seed)
        direction = self.autopilot.choose(
            self.snake,
            self.obstacles,
            self.orb,
            self.generated_chunks,
        )
        self.snake.command_direction(direction)

    def update(self, dt: float) -> None:
        if self.demo and self.game_over:
            self.demo_restart_in -= dt
            if self.demo_restart_in <= 0:
                self.reset(start_immediately=True)
            return
        if not self.started or self.game_over:
            return
        self.t += dt
        if self.demo:
            self.demo_run_time += dt
            self.demo_total_time += dt
        self._update_camera(dt)
        self._generate_visible_chunks()

        self.time_since_move += dt
        step_interval = 1.0 / settings.move_speed(self.score)
        if self.time_since_move < step_interval:
            return
        self.time_since_move -= step_interval

        if self.demo:
            self._command_autopilot()

        new_head = self.snake.step()

        if self.snake.hits_self() or new_head in self.obstacles:
            self.game_over = True
            if self.demo:
                cause = "self" if self.snake.hits_self() else "block"
                self.demo_lives.append((self.demo_run_time, self.score, cause))
                self.demo_restart_in = RESTART_DELAY
            return

        if new_head == self.orb:
            self.snake.grow(1)
            self.score += 1
            self.orb = orb_mod.spawn(
                set(self.snake.body) | self.obstacles,
                self.obstacles,
                self.camera_col,
                self.camera_row,
                self.snake.head,
            )

    def draw(self) -> None:
        move_progress = min(1.0, self.time_since_move * settings.move_speed(self.score))
        rendered_body = self.snake.interpolated_body(move_progress)
        renderer.draw_background(self.internal)
        renderer.draw_obstacles(self.internal, self.obstacles, self.camera_col, self.camera_row)
        renderer.draw_orb(self.internal, self.orb, self.camera_col, self.camera_row, self.t)
        renderer.draw_snake(self.internal, rendered_body, self.camera_col, self.camera_row)
        renderer.draw_scent_pulse(
            self.internal,
            rendered_body[0],
            self.orb,
            self.camera_col,
            self.camera_row,
            self.t,
        )
        if self.touch_controls and self.started and not self.game_over:
            if self.joystick_active and self.joystick_center and self.joystick_position:
                renderer.draw_joystick(
                    self.internal,
                    self.joystick_center,
                    self.joystick_position,
                )
        renderer.draw_text_centered(self.internal, self.font, f"SCORE: {self.score}", 16)
        if self.game_over and not self.demo:
            renderer.draw_game_over_screen(
                self.internal,
                self.title_font,
                self.card_font,
                self.score,
                self.touch_controls,
            )
        elif not self.started and not self.demo:
            renderer.draw_start_screen(
                self.internal,
                self.title_font,
                self.card_font,
                self.touch_controls,
            )

        pygame.display.flip()
        if not self.splash_hidden:
            hide_web_splash()
            self.splash_hidden = True

    def demo_report(self) -> str:
        completed = list(self.demo_lives)
        current = (self.demo_run_time, self.score, "playing")
        # A life that just ended is already in ``completed``; don't count it twice.
        samples = completed + ([] if self.game_over and completed else [current])

        def _avg(pairs, index: int) -> float:
            return sum(pair[index] for pair in pairs) / len(pairs)

        lines = [
            "DEMO_REPORT",
            f"simulated_play={self.demo_total_time:.2f}",
            f"deaths={len(completed)}",
            f"avg_survival={_avg(samples, 0):.2f}",
            f"avg_score={_avg(samples, 1):.2f}",
            f"best_score={max(pair[1] for pair in samples)}",
            f"current_survival={current[0]:.2f}",
            f"current_score={current[1]}",
            f"current_length={len(self.snake.body)}",
        ]
        if completed:
            lines.append(f"avg_completed_survival={_avg(completed, 0):.2f}")
            lines.append(f"avg_completed_score={_avg(completed, 1):.2f}")
            lines.append(
                "completed="
                + ",".join(f"{survived:.1f}s/{score}/{cause}" for survived, score, cause in completed)
            )
        return "\n".join(lines)


async def main():
    limit = bench_seconds()
    game = Game()
    running = True
    benchmarking = limit is not None and game.demo
    bench_frames = 0
    frame_limit = int(limit * settings.FPS) if benchmarking and limit is not None else 0
    next_report = 15.0
    deaths_printed = 0
    while running:
        if benchmarking:
            dt = 1.0 / settings.FPS
            bench_frames += 1
        else:
            dt = game.clock.tick(settings.FPS) / 1000.0
        for event in pygame.event.get():
            running = game.handle_event(event)
        game.update(dt)
        game.draw()
        if benchmarking:
            while deaths_printed < len(game.demo_lives):
                survived, score, cause = game.demo_lives[deaths_printed]
                print(
                    f"demo death: survival={survived:.1f}s score={score} cause={cause}",
                    flush=True,
                )
                deaths_printed += 1
            if game.demo_total_time >= next_report:
                print(
                    f"demo t={game.demo_total_time:.0f}s score={game.score} "
                    f"length={len(game.snake.body)} deaths={deaths_printed}",
                    flush=True,
                )
                next_report += 15.0
            if bench_frames >= frame_limit:
                print(game.demo_report(), flush=True)
                break
        await asyncio.sleep(0)  # yield to browser event loop under pygbag

    pygame.quit()


if __name__ == "__main__":
    asyncio.run(main())
