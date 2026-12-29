"""Timers and thread-safe messages for the interface thread."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot


class Mailbox(QObject):
    """Hands messages from any thread to ``receive`` on the interface thread, in order.

    Nothing polls for them, and nothing arrives after ``close``.
    """

    _posted = Signal(object)

    def __init__(self, receive: Callable[..., None]) -> None:
        super().__init__()
        self._receive: Callable[..., None] | None = receive
        self._posted.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def post(self, *message: object) -> None:
        if self._receive is not None:
            self._posted.emit(message)

    @Slot(object)
    def _deliver(self, message: tuple) -> None:
        if self._receive is not None:
            self._receive(*message)

    def close(self) -> None:
        self._receive = None


class Scheduler(QObject):
    """One-shot timers that can be cancelled, in milliseconds."""

    def after(self, delay: int, callback: Callable[[], None]) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        if delay <= 50:  # Fades and video frames follow a clock.
            timer.setTimerType(Qt.TimerType.PreciseTimer)

        def fire() -> None:
            timer.deleteLater()
            callback()

        timer.timeout.connect(fire)
        timer.start(delay)
        return timer

    def after_cancel(self, timer: QTimer) -> None:
        timer.stop()
        timer.deleteLater()


def every(owner: QObject, interval: int, callback: Callable[[], None]) -> QTimer:
    """A repeating timer that ends with its owner; the caller starts it."""
    timer = QTimer(owner)
    timer.setInterval(interval)
    timer.timeout.connect(callback)
    return timer
