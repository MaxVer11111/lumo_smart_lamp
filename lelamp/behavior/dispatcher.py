"""Validate the entire event before constructing any executable job."""

from ..intelligence.schemas import BehaviorEvent, InvalidEvent
from .expressions import EXPRESSION_PRESETS, ExpressionPlayback
from .manager import DispatchResult, Job, Priority


class UnsupportedAction(ValueError):
    pass


class CommandDispatcher:
    def __init__(self, registry, manager, motion, lighting=None, tts=None):
        self.registry = registry
        self.manager = manager
        self.motion = motion
        self.lighting = lighting
        self.tts = tts

    def validate(self, raw, *, motion_ready=True, lighting_ready=True):
        event = BehaviorEvent.parse(raw)
        for action in event.actions:
            if action.type == "motion":
                capability = self.registry.motions.get(action.name)
                if capability is None:
                    raise InvalidEvent("Unregistered motion")
                if not capability.enabled or not motion_ready:
                    raise UnsupportedAction("Motion is unavailable or lacks local authorization")
                flag = capability.allow_autonomous if event.intent == "emotion_expression" else capability.allow_explicit
                if not flag:
                    raise UnsupportedAction("Motion is unavailable for that kind of interaction")
            if action.type == "lighting" and (self.registry.lighting is None or not lighting_ready):
                raise UnsupportedAction("Lighting is unavailable")
            if action.type == "expression":
                preset = EXPRESSION_PRESETS.get(action.name)
                if preset is None:
                    raise InvalidEvent("Unregistered expression preset")
                if not self.registry.expression_motion(
                        preset, motion_ready=motion_ready, lighting_ready=lighting_ready):
                    raise UnsupportedAction("Expression preset is unavailable or lacks local authorization")
        return event

    def dispatch_motor(self, ticket, command):
        # Only called by the local router. LLM events cannot select this job.
        if command.operation == "repeat":
            command = self.manager.last_adjustment()
        if command is None or command.operation not in ("relative", "neutral"):
            self.manager.discard(ticket)
            return DispatchResult("rejected", "No adjustment to repeat" if command is None
                                  else "Unsupported adjustment")
        ticket.trace.mark("validated")

        def adjust(cancel):
            return self.motion.adjust(command, cancel)

        job = Job(ticket, "motion", "motor_" + command.operation, Priority.P1, adjust,
                  adjustment=command if command.operation == "relative" else None)
        return self.manager.submit(ticket, [job])

    def dispatch(self, ticket, raw):
        if not self.manager.accepts(ticket):
            return None, DispatchResult("rejected", "Interaction is stale, expired or already dispatched")
        ticket.trace.mark("validation_started")
        motion_ready, lighting_ready = self.manager.capabilities_ready()
        try:
            event = self.validate(raw, motion_ready=motion_ready, lighting_ready=lighting_ready)
        except InvalidEvent as exc:
            self.manager.discard(ticket)
            return None, DispatchResult("rejected", str(exc))
        except UnsupportedAction as exc:
            self.manager.discard(ticket)
            return None, DispatchResult("unsupported", str(exc))

        finally:
            ticket.trace.mark("validation_finished")

        ticket.trace.mark("validated")
        if event.intent == "stop":
            return event, self.manager.submit(ticket, (), stop=True)
        priority = _priority(event)
        jobs = []
        for action in event.actions:
            if action.type == "motion":
                capability = self.registry.motions[action.name]

                def play(cancel, capability=capability):
                    return self.motion.play(capability, cancel)

                jobs.append(Job(ticket, "motion", action.name, priority, play))
            elif action.type == "lighting":

                def light(cancel, action=action):
                    applied = self.lighting.execute(action.operation, action.value, cancel=cancel)
                    if applied:
                        ticket.trace.mark("lighting_applied")
                    return applied

                jobs.append(Job(ticket, "lighting", action.operation, priority, light))
            elif action.type == "expression":
                preset = EXPRESSION_PRESETS[action.name]
                playback = ExpressionPlayback(preset)
                capability = self.registry.motions[preset.motion]

                def express_motion(cancel):
                    return playback.play_motion(self.motion, capability, cancel)

                def express_lighting(cancel):
                    return playback.play_lighting(self.lighting, cancel)

                jobs.extend((Job(ticket, "motion", action.name, priority, express_motion, group=playback),
                             Job(ticket, "lighting", action.name, priority, express_lighting, group=playback)))
        if self.tts and event.speech.strip():
            ticket.trace.mark("tts_text_ready")

            def speak(cancel):
                if cancel.is_set():
                    return False
                return self.tts.speak(event.speech, cancel, ticket.id)

            jobs.append(Job(ticket, "audio", "speech", priority, speak))
        return event, self.manager.submit(ticket, jobs)

    def stream_speech(self, ticket, event, buffer):
        def speak(cancel):
            return buffer.play(self.tts, cancel, ticket.id)

        return self.manager.submit(
            ticket, [Job(ticket, "audio", "streaming speech", _priority(event), speak)], continuation=True)


def _priority(event):
    if event.intent == "emotion_expression":
        return Priority.P2
    if event.intent in ("conversation", "no_action"):
        return Priority.P3
    return Priority.P1
