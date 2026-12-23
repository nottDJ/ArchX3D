"""Keep this computer's automatic ports usable while ArchX3D runs.

Windows gives out ports for new local connections in order, 49152 to 65535 and
round again. A VPN or virtual-machine networking can reserve a block of them,
and while the counter is inside that block **every** new connection on the
computer's own address is refused with error 10013: the event loop cannot
start, and the app's window cannot reach its own backend. Nothing skips the
block; each refusal moves the counter on by one.

On the development machine the block was 1,976 ports, an eighth of the range,
and one launch in eight failed with "ArchX3D could not start".

Asking for a port moves the counter just as a connection does, so asking until
one is granted steps over the block, in about a tenth of a second.
"""

from __future__ import annotations

import socket
import threading
from typing import Callable

#: WSAEACCES: the port offered is reserved by something else.
_REFUSED = 10013

#: More than the whole automatic range, so a full turn is always enough.
_LIMIT = 20_000


def _automatic_port_granted() -> bool:
    """Ask for one automatic port and give it straight back."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 0))
        return True
    except OSError as error:
        # Any other trouble is not this one, and asking again will not cure it.
        return getattr(error, "winerror", None) != _REFUSED
    finally:
        probe.close()


def step_over_reserved(granted: Callable[[], bool] = _automatic_port_granted,
                       limit: int = _LIMIT) -> int:
    """Ask for ports until one is granted. Returns how many were refused."""
    for refused in range(limit):
        if granted():
            return refused
    return limit


def keep_clear(interval: float = 0.25) -> threading.Event:
    """Go on stepping over the block for as long as the program runs.

    A browser engine moves the counter about at random, so it can land inside
    the block at any time. The page repeats what was refused meanwhile
    (web/lib/engineFetch.ts).
    Returns an event that stops the checking when set.
    """
    stop = threading.Event()

    def watch() -> None:
        while not stop.wait(interval):
            step_over_reserved()

    threading.Thread(target=watch, name="local-ports", daemon=True).start()
    return stop
