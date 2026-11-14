"""Hidden demo / recording mode switches.

Normal play never calls this. Native runs opt in with ``SNAKE_DEMO=1`` or
``--demo``. The web build opts in with ``?demo=1``. F8 toggles it at runtime.
"""

import os
import sys

# Freeze on the board this long after a demo death, then start the next life.
RESTART_DELAY = 0.7

_TRUTHY = {"1", "true", "yes", "on", "y"}


def _truthy(value: str) -> bool:
    return value.strip().lower() in _TRUTHY


def demo_enabled_at_launch(argv: list[str] | None = None) -> bool:
    """True when this process should start directly in demo mode."""
    if _truthy(os.environ.get("SNAKE_DEMO", "")):
        return True
    args = sys.argv if argv is None else argv
    for arg in args[1:]:
        if arg == "--demo":
            return True
        if arg.startswith("--demo=") and _truthy(arg.split("=", 1)[1]):
            return True
    return _web_query_requests_demo()


def bench_seconds() -> float | None:
    """Optional simulated-play limit (``SNAKE_DEMO_SECONDS``) for headless checks."""
    raw = os.environ.get("SNAKE_DEMO_SECONDS", "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def recording_window_size() -> tuple[int, int] | None:
    """Parse ``SNAKE_SIZE`` (``1280x720``) into a pixel size, if it is set."""
    raw = os.environ.get("SNAKE_SIZE", "").strip().lower().replace("×", "x").replace(" ", "")
    if not raw or "x" not in raw:
        return None
    width_text, height_text = raw.split("x", 1)
    try:
        width, height = int(width_text), int(height_text)
    except ValueError:
        return None
    if width <= 0 or height <= 0:
        return None
    return width, height


def _web_query_requests_demo() -> bool:
    """Read ``?demo=1`` from the page URL. Native runs have no page URL."""
    if sys.platform != "emscripten":
        return False
    try:
        from platform import window

        location = window.location
        search = str(getattr(location, "search", "") or "")
        if not search:
            href = str(getattr(location, "href", "") or "")
            search = href.split("?", 1)[1] if "?" in href else ""
    except Exception:
        return False
    return _query_has_demo(search)


def _query_has_demo(search: str) -> bool:
    if search.startswith("?"):
        search = search[1:]
    search = search.split("#", 1)[0]
    for part in search.split("&"):
        if not part:
            continue
        key, _, value = part.partition("=")
        if key.strip().lower() == "demo" and (value == "" or _truthy(value)):
            return True
    return False
