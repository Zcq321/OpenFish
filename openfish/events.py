"""Progress of a turn in flight, for clients that watch it as it runs.

Nothing is written or sent unless a caller attached an observer, so chat over
QQ, scheduled work and background tasks behave exactly as before.
"""

import contextvars

current = contextvars.ContextVar("openfish_observer", default=None)


def attach(sink):
    """Collect {"type": ..., ...} progress events through `sink` until detach."""
    return current.set(sink)


def detach(token):
    current.reset(token)


def emit(kind, **data):
    sink = current.get()
    if sink is not None:
        try:
            sink({"type": kind, **data})
        except Exception:
            pass  # A watching client must never break the turn it is watching.
