"""Jogging: moving a stage for as long as somebody holds a button, and never longer.

The Positioner profile's ``jog(channel, speed)`` moves a channel continuously, but only for a moment: a caller that holds a button calls it
again every 0.1 s (``RENEW_S``), and the channel stops 0.25 s (``JOG_S``) after the last call. So a closed browser, a lost network or a crashed script
never leaves a stage running into its end stop. ``Jogs`` does the bookkeeping for a driver::

    from laborchestra.jog import Jogs

    class MyStage(Device):
        def connect(self):
            ...
            self._jogs = Jogs(self, start=self._start_jog, halt=self._halt_jog)

        def _start_jog(self, channel, speed):     # speed -1 to 1 (a fraction of the channel's velocity); called again when it changes
            ...                                      # start a continuous move (or change its speed)

        def _halt_jog(self, channel):              # the caller let go, was silent for JOG_S, or the device stops
            ...                                      # stop the move; the target is where the stage stopped

        @action
        def jog(self, channel: int, speed: float):
            self._jogs.jog(channel, speed)

        @action
        def stop(self, channel: int | None = None):
            self._jogs.forget(channel)               # a stop ends a jog too; the next jog call starts again
            ...
"""

from __future__ import annotations

import threading
import time
from typing import Callable

JOG_S = 0.25  # a jog stops this long after its last call
RENEW_S = 0.1  # how often a caller that holds a button calls jog again
_CHANGE = 0.05  # a new speed that differs by less than this keeps the move as it is (an analog stick changes a little all the time)


class Jogs:
    """The jogging channels of one device: starts a move at the first call, changes it when the speed changes, and halts it when the
    calls stop. ``start(channel, speed)`` and ``halt(channel)`` are the driver's; they are called one at a time (never two at once), and
    halt is also called for every jogging channel when the device stops. An error in ``halt`` is logged (the next call tries again).
    ``restart_s``: call ``start`` again after this long even when the speed is the same, for hardware whose continuous move is a long move
    that ends by itself (a number of steps)."""

    def __init__(self, device, start: Callable[[int, float], None], halt: Callable[[int], None], timeout_s: float = JOG_S,
                 restart_s: float | None = None):
        self._device, self._start, self._halt, self._timeout, self._restart = device, start, halt, timeout_s, restart_s
        self._lock = threading.RLock()
        self._jogging: dict[int, tuple[float, float, float]] = {}  # channel -> (speed, deadline, when start was called)
        self._thread: threading.Thread | None = None

    def jog(self, channel: int, speed: float) -> None:
        """What the driver's ``jog`` action calls: -1 to 1, 0 halts."""
        if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not -1 <= speed <= 1:
            raise ValueError(f"The speed of a jog is -1 to 1 (a fraction of the channel's velocity, the sign the direction), not {speed!r}")
        with self._lock:
            if speed == 0:
                if self._jogging.pop(channel, None) is not None:
                    self._halt(channel)
                return
            before, now = self._jogging.get(channel), time.monotonic()
            if (before is None or (before[0] > 0) != (speed > 0) or abs(before[0] - speed) >= _CHANGE
                    or (self._restart is not None and now - before[2] >= self._restart)):
                self._start(channel, float(speed))
                current, started = float(speed), now
            else:
                current, started = before[0], before[2]
            self._jogging[channel] = (current, now + self._timeout, started)
            self._watch()

    def forget(self, channel: int | None = None) -> None:
        """The channel (or every channel) was stopped by other means (the driver's ``stop``): no halt is sent, and the next jog call
        starts a new move."""
        with self._lock:
            if channel is None:
                self._jogging.clear()
            else:
                self._jogging.pop(channel, None)

    def is_jogging(self, channel: int) -> bool:
        """Whether the channel moves because of a jog (until its halt)."""
        with self._lock:
            return channel in self._jogging

    def _watch(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, name=f"jog-{getattr(self._device, 'id', '')}", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while True:
            time.sleep(0.02)
            stopping = not self._device.running
            with self._lock:
                now = time.monotonic()
                due = [c for c, (_, deadline, _) in self._jogging.items() if stopping or deadline <= now]
                for channel in due:
                    self._jogging.pop(channel, None)
                    try:
                        self._halt(channel)
                    except Exception as e:  # noqa: BLE001: the driver's error, reported; the thread must keep watching the others
                        self._device.log.warning("Could not halt the jog of channel %s: %s", channel, e)
                if not self._jogging:
                    self._thread = None
                    return
