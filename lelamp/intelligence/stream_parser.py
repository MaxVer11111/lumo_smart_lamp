"""Incrementally frame and validate the action-first NDJSON protocol."""

from dataclasses import dataclass

from .schemas import MAX_SPEECH, BehaviorEvent, InvalidEvent, load_event

MAX_LINE = 4096
MAX_SEGMENT = 240
MAX_STREAM = 16_384


@dataclass(frozen=True)
class Decision:
    fields: dict
    event: BehaviorEvent


@dataclass(frozen=True)
class Speech:
    text: str


class StreamParser:
    def __init__(self):
        self._pending = ""
        self._decision = None
        self._seen = set()
        self._length = self._speech_length = 0

    def feed(self, delta):
        self._length += len(delta)
        if self._length > MAX_STREAM:
            raise InvalidEvent("Behavior stream exceeds the size limit")
        lines = (self._pending + delta).split("\n")
        self._pending = lines.pop()
        for line in lines:
            if event := self._parse(line):
                yield event
        if len(self._pending) > MAX_LINE:
            raise InvalidEvent("Behavior event exceeds the size limit")

    def finish(self):
        if event := self._parse(self._pending):
            yield event
        self._pending = ""
        if self._decision is None:
            raise InvalidEvent("Behavior stream ended without a decision")

    def _parse(self, line):
        if len(line) > MAX_LINE:
            raise InvalidEvent("Behavior event exceeds the size limit")
        if not line.strip():
            return None
        fields = load_event(line)
        if not isinstance(fields, dict):
            raise InvalidEvent("Expected a typed behavior event")
        kind = fields.pop("type", None)
        if kind == "decision" and self._decision is None and "speech" not in fields:
            fields["speech"] = ""
            self._decision = BehaviorEvent.from_fields(fields)
            return Decision(fields, self._decision)
        if kind != "speech" or self._decision is None or self._decision.intent == "stop":
            raise InvalidEvent("Expected one decision followed by speech events")
        text = fields.get("text")
        if set(fields) != {"text"} or not isinstance(text, str) or len(text) > MAX_SEGMENT:
            raise InvalidEvent("Invalid speech event")
        text = text.strip()
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise InvalidEvent("Invalid speech encoding") from None
        if not text or text in self._seen:
            return None
        self._speech_length += len(text) + bool(self._seen)
        if self._speech_length > MAX_SPEECH:
            raise InvalidEvent("Behavior stream exceeds the speech limit")
        self._seen.add(text)
        return Speech(text)
