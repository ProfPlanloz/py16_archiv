"""Thread-safe hand-off from worker threads to the Tk main thread (no Tk import).

Worker threads must never call Tk directly, not even ``after()``. They post
calls or set coalesced values here; the main thread drains the queue from a
periodic ``after()`` callback. Rapid values such as progress and status are
coalesced to the newest one, so a fast worker cannot flood the event loop, but
a value never jumps over a later posted call: a dialog posted after
``progress=100`` still sees 100 even if ``progress=0`` follows it.
"""

import threading


class UiQueue:
    def __init__(self):
        self._lock = threading.Lock()
        self._events = []
        self._pending = {}

    def post(self, func, *args):
        """Run ``func(*args)`` on the main thread, in order."""
        with self._lock:
            self._events.append(('call', func, args))
            # Later values must not be merged into events before this call.
            self._pending = {}

    def set_value(self, key, apply, value):
        """Apply ``apply(value)`` on the main thread; only the newest value counts."""
        with self._lock:
            event = self._pending.get(key)
            if event is None:
                event = ['value', apply, value]
                self._pending[key] = event
                self._events.append(event)
            else:
                event[1], event[2] = apply, value

    def drain(self):
        """Run everything queued so far (main thread only). Returns the count."""
        with self._lock:
            events, self._events, self._pending = self._events, [], {}
        for kind, func, payload in events:
            if kind == 'call':
                func(*payload)
            else:
                func(payload)
        return len(events)
