"""Track the current turn and a bounded, in-memory conversation."""

from collections import deque
from threading import Lock

from ..ai_config import redact_secrets


class Session:
    def __init__(self, manager, *, preempt=False, history_turns=0):
        if not 0 <= history_turns <= 20:
            raise ValueError("LLM_HISTORY_TURNS must be between 0 and 20")
        self.manager = manager
        self.preempt = preempt
        self._history = deque(maxlen=history_turns)
        self._lock = Lock()

    def begin(self, state):
        with self._lock:
            ticket = self.manager.begin_interaction(preempt=self.preempt)
            self.state(ticket, state)
            return ticket

    def state(self, ticket, state):
        self.manager.set_runtime(state, ticket=ticket)
        ticket.trace.mark(f"interaction_{state.lower()}")

    def messages(self):
        with self._lock:
            return tuple(message.copy() for turn in self._history for message in turn)

    def remember(self, ticket, user, assistant):
        if self._history.maxlen and assistant.strip():
            with self._lock:
                if self.manager.is_current(ticket):
                    self._history.append((
                        {"role": "user", "content": redact_secrets(user[:2000])},
                        {"role": "assistant", "content": redact_secrets(assistant)},
                    ))

    def clear(self):
        with self._lock:
            self._history.clear()
