import json
import threading
from dataclasses import replace
from unittest.mock import Mock, call

from lelamp.ai_runtime import AIRuntime
from lelamp.behavior.capabilities import CapabilityRegistry, profile_fingerprint, recording_fingerprint
from lelamp.behavior.motion import RecordedMotion
from lelamp.demo_motion import JOINTS, DemoPlayer, MotionProfile
from lelamp.intelligence.prompts import system_prompt
from lelamp.lighting.controller import LightingController
from test_demo import Calibration, profile_data
from test_llm_integration import Harness, STOP, gesture, light, raw


def expression(name="warm_greeting"):
    return {"type": "expression", "name": name}


GREETING = raw("emotion_expression", [expression()])


class ExpressionTests(Harness):
    def setup_expression(self, **manager_options):
        self.output = Mock()
        self.color = Mock()
        self.lighting = LightingController(
            write_output=self.output, write_color=self.color, fade_seconds=0,
            colors={"default": (20, 40, 60), "reading": (220, 235, 255), "night": (255, 150, 60)})
        self.output.reset_mock()
        self.color.reset_mock()
        registry = CapabilityRegistry(simulated=True, lighting=self.lighting, expressions_enabled=True)
        self.build(lighting=self.lighting, registry=registry, **manager_options)

    def hold_motion(self, release, *, before_first_frame=None):
        def play(capability, cancel, *, on_first_frame):
            if before_first_frame:
                before_first_frame.set()
                release.wait(2)
                if cancel.is_set():
                    return False
                on_first_frame()
            else:
                on_first_frame()
                release.wait(2)
            return not cancel.is_set()

        self.motion.play.side_effect = play
        self.addCleanup(release.set)

    def test_prompt_and_validation_use_only_available_autonomous_presets(self):
        self.setup_expression()
        self.assertEqual([preset["name"] for preset in self.registry.prompt_data()["expressions"]],
                         ["warm_greeting", "celebrate", "gentle_empathy"])
        self.assertIn('"const": "expression"', system_prompt(self.registry.prompt_data()))
        self.registry.motions["greeting"] = replace(self.registry.motions["greeting"], allow_autonomous=False)
        self.assertNotIn("warm_greeting", system_prompt(self.registry.prompt_data()))
        self.assertNotIn('"const": "expression"',
                         system_prompt(self.registry.prompt_data(lighting_ready=False)))
        self.assertEqual(self.submit(GREETING).status, "unsupported")
        for actions in ([expression("unknown")], [expression(), gesture()], [expression(), light()],
                        [dict(expression(), color=[0, 0, 0])]):
            self.assertEqual(self.submit(raw("emotion_expression", actions)).status, "rejected")
        self.assertEqual(self.submit(raw("motion_control", [expression()])).status, "rejected")
        self.registry.expressions_enabled = False
        self.assertEqual(self.submit(raw("emotion_expression", [expression("celebrate")])).status, "unsupported")
        self.motion.play.assert_not_called()
        self.output.assert_not_called()

    def test_effect_waits_for_first_frame_and_preserves_reading_and_manual_color(self):
        self.setup_expression()
        self.lighting.set_mode("reading")
        self.lighting.set_color((100, 120, 140))
        self.output.reset_mock()
        self.color.reset_mock()
        prepared, release = threading.Event(), threading.Event()
        self.hold_motion(release, before_first_frame=prepared)
        ticket = self.manager.begin_interaction()
        _, result = self.dispatcher.dispatch(ticket, GREETING)
        self.assertTrue(prepared.wait(1))
        self.output.assert_not_called()
        release.set()
        self.assertEqual(self.outcomes(result), ["success", "success"])
        self.assertEqual(self.output.call_args_list, [call(90), call(85)])
        self.assertEqual(self.color.call_args_list, [call((139, 138, 135)), call((100, 120, 140))])
        self.assertEqual(self.lighting.mode, "reading")
        self.assertEqual(self.lighting.state(), {"on": True, "brightness": 85})
        metrics = ticket.trace.snapshot()["metrics"]
        self.assertGreaterEqual(metrics["expression_light_start_delay_ms"], 0)
        self.assertGreaterEqual(metrics["expression_light_restore_delay_ms"], 0)

    def test_dark_lamp_restores_before_a_new_lighting_command(self):
        self.setup_expression()
        lit, release = threading.Event(), threading.Event()
        self.output.side_effect = lambda level: lit.set() if level == 8 else None
        self.hold_motion(release)
        result = self.submit(GREETING)
        self.assertTrue(lit.wait(1))
        self.assertEqual(self.lighting.state(), {"on": False, "brightness": 65})
        followup = self.submit(raw("light_control", [light()]))
        self.assertEqual(self.outcomes(followup), ["success"])
        self.assertEqual(self.output.call_args_list, [call(8), call(0), call(65)])
        self.assertEqual(self.color.call_args_list, [call((255, 190, 120)), call((20, 40, 60))])
        release.set()
        self.assertEqual(self.outcomes(result), ["cancelled", "cancelled"])

    def test_stop_during_motion_preparation_never_lights(self):
        self.setup_expression()
        prepared, release = threading.Event(), threading.Event()
        self.hold_motion(release, before_first_frame=prepared)
        expression_result = self.submit(GREETING)
        self.assertTrue(prepared.wait(1))
        self.assertEqual(self.submit(STOP).status, "success")
        release.set()
        self.assertEqual(self.outcomes(expression_result), ["cancelled", "cancelled"])
        self.output.assert_not_called()

    def test_shutdown_restores_an_active_effect(self):
        self.setup_expression()
        lit = threading.Event()
        self.output.side_effect = lambda level: lit.set() if level == 8 else None

        def play(capability, cancel, *, on_first_frame):
            on_first_frame()
            cancel.wait(2)
            return not cancel.is_set()

        self.motion.play.side_effect = play
        result = self.submit(GREETING)
        self.assertTrue(lit.wait(1))
        self.manager.close()
        self.assertEqual(self.outcomes(result), ["cancelled", "cancelled"])
        self.assertEqual(self.output.call_args_list, [call(8), call(0)])

    def test_busy_lane_blocks_both_group_jobs_until_they_expire(self):
        for busy_lane in ("motion", "lighting"):
            with self.subTest(busy_lane=busy_lane):
                self.setup_expression(interaction_ttl=0.25)
                entered, release = threading.Event(), threading.Event()
                self.addCleanup(release.set)

                def block(*_, **__):
                    entered.set()
                    return release.wait(2)

                if busy_lane == "motion":
                    self.motion.play.side_effect = block
                    standalone = raw("motion_control", [gesture()])
                else:
                    self.output.side_effect = block
                    standalone = raw("light_control", [light()])
                blocker = self.submit(standalone)
                self.assertTrue(entered.wait(1))
                queued = self.submit(GREETING)
                self.assertEqual(queued.status, "accepted")
                self.assertEqual(self.outcomes(queued), ["cancelled", "cancelled"])
                self.assertEqual(self.motion.play.call_count, int(busy_lane == "motion"))
                self.assertEqual(self.output.call_count, int(busy_lane == "lighting"))
                release.set()
                self.assertEqual(self.outcomes(blocker), ["success"])

    def test_full_lane_rejects_both_jobs_without_a_light_write(self):
        self.setup_expression(queue_size=1)
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def block(*_, **__):
            entered.set()
            return release.wait(2)

        self.motion.play.side_effect = block
        first = self.submit(raw("motion_control", [gesture()]))
        self.assertTrue(entered.wait(1))
        second = self.submit(raw("motion_control", [gesture("shake")]))
        rejected = self.submit(GREETING)
        self.assertEqual(rejected.status, "rejected")
        self.assertEqual(rejected.jobs, ())
        self.output.assert_not_called()
        release.set()
        self.assertEqual(self.outcomes(first), ["success"])
        self.assertEqual(self.outcomes(second), ["success"])

    def test_motion_fault_restores_lights_and_keeps_explicit_control_available(self):
        self.setup_expression()

        def play(capability, cancel, *, on_first_frame):
            on_first_frame()
            raise ConnectionError

        self.motion.play.side_effect = play
        self.assertEqual(self.outcomes(self.submit(GREETING)), ["failed", "cancelled"])
        self.assertEqual(self.manager.state()["motion"], "ERROR")
        self.assertEqual(self.output.call_args_list, [call(8), call(0)])
        self.assertEqual(self.outcomes(self.submit(raw("light_control", [light()]))), ["success"])

    def test_initial_lighting_fault_cancels_the_motion_waiting_on_its_first_frame(self):
        self.setup_expression()

        def output(level):
            if level:
                raise OSError

        self.output.side_effect = output
        self.motion.play.side_effect = lambda capability, cancel, on_first_frame: (
            on_first_frame() or not cancel.is_set())
        self.assertEqual(self.outcomes(self.submit(GREETING)), ["cancelled", "failed"])
        self.assertEqual(self.manager.state()["lighting"], "ERROR")
        self.assertEqual(self.output.call_args_list, [call(8), call(0)])
        self.motion.stop.assert_called_once()

    def test_restore_failure_is_reported_and_locks_the_lighting_lane(self):
        self.setup_expression()
        self.output.side_effect = [None, OSError()]
        self.motion.play.side_effect = lambda capability, cancel, on_first_frame: (
            on_first_frame() or True)
        self.assertEqual(self.outcomes(self.submit(GREETING)), ["success", "failed"])
        self.assertEqual(self.manager.state()["lighting"], "ERROR")
        self.assertEqual(self.submit(raw("light_control", [light()])).status, "unsupported")

    def test_chat_and_voice_paths_accept_batch_and_streaming_presets(self):
        self.setup_expression()

        def play(capability, cancel, *, on_first_frame):
            on_first_frame()
            return not cancel.is_set()

        async def stream(*args, **kwargs):
            event = json.loads(GREETING)
            event.pop("speech")
            yield json.dumps({"type": "decision", **event}) + "\n"
            yield '{"type":"speech","text":"Good morning!"}\n'

        self.motion.play.side_effect = play
        llm = Mock(timeout=2)
        llm.decide.return_value = GREETING
        llm.stream = stream
        asr = Mock()
        asr.transcribe.return_value = "Good morning!"
        for streaming in (False, True):
            runtime = AIRuntime(llm, self.registry, self.dispatcher, self.manager, asr=asr,
                                recorder=Mock(return_value=b"audio"), output=Mock(), streaming_llm=streaming)
            self.assertEqual(self.outcomes(runtime.text("Good morning!")), ["success", "success"])
            self.assertEqual(self.outcomes(runtime.voice(0, 1)), ["success", "success"])
        self.assertEqual(self.motion.play.call_count, 4)

    def test_voice_lighting_controls_work_with_expressions_enabled(self):
        self.setup_expression()
        cases = {
            "开灯": (light("turn_on"), 65, True, "default"),
            "把亮度设到百分之四十": (light("set_brightness", value=40), 40, True, "default"),
            "调亮一点": (light("increase_brightness", value=10), 50, True, "default"),
            "调暗一点": (light("decrease_brightness", value=10), 40, True, "default"),
            "切换到阅读模式": (light("reading_mode"), 85, True, "reading"),
            "切换到夜间模式": (light("night_mode"), 12, True, "night"),
            "关灯": (light("turn_off"), 12, False, "night"),
        }

        def decide(text, capabilities):
            self.assertTrue(capabilities["expressions"])
            return raw("light_control", [cases[text][0]])

        async def stream(text, capabilities, **kwargs):
            event = json.loads(decide(text, capabilities))
            event.pop("speech")
            yield json.dumps({"type": "decision", **event}) + "\n"

        asr = Mock()
        for streaming in (False, True):
            for fast_path in (False, True):
                with self.subTest(streaming=streaming, fast_path=fast_path):
                    self.lighting.set_mode("default")
                    self.lighting.turn_off()
                    self.color.reset_mock()
                    llm = Mock(timeout=2)
                    llm.decide.side_effect = decide
                    llm.stream = Mock(side_effect=stream)
                    runtime = AIRuntime(
                        llm, self.registry, self.dispatcher, self.manager, asr=asr,
                        recorder=Mock(return_value=b"audio"), output=Mock(),
                        streaming_llm=streaming, fast_path=fast_path)
                    for text, (_, brightness, on, mode) in cases.items():
                        asr.transcribe.return_value = text
                        result = runtime.voice(device=0, duration=1)
                        self.assertEqual(self.outcomes(result), ["success"])
                        self.assertEqual(self.lighting.state(), {"brightness": brightness, "on": on})
                        self.assertEqual(self.lighting.mode, mode)
                        self.output.assert_called_with(brightness if on else 0)
                    self.assertEqual(self.color.call_args_list, [call((220, 235, 255)), call((255, 150, 60))])
                    provider = llm.stream if streaming else llm.decide
                    self.assertEqual(provider.call_count, 3 if fast_path else len(cases))
        self.motion.play.assert_not_called()

    def test_first_frame_callback_comes_after_a_successful_recorded_motion_write(self):
        data = profile_data()
        data["ai_motion"] = {
            "profile_sha256": profile_fingerprint(MotionProfile(data)),
            "actions": {"greeting": {"recording_sha256": recording_fingerprint("greeting.csv"),
                                     "max_scale": 0.25, "allow_autonomous": True}},
        }
        profile = MotionProfile(data)
        robot = Mock(id="test", calibration={"test": Calibration()}, is_calibrated=True)
        robot.get_observation.return_value = dict.fromkeys(JOINTS, 0)
        lighting = LightingController()
        registry = CapabilityRegistry(simulated=False, motion=True, profile=profile, lighting=lighting,
                                      expressions_enabled=True)
        self.assertEqual([item["name"] for item in registry.prompt_data()["expressions"]], ["warm_greeting"])
        motion = RecordedMotion(DemoPlayer(robot, profile), 0.25)
        cancel = threading.Event()

        def first_frame():
            robot.send_action.assert_called_once()
            cancel.set()

        self.assertFalse(motion.play(registry.motions["greeting"], cancel, on_first_frame=first_frame))
        robot.send_action.assert_called_once()
