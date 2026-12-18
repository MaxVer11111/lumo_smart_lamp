import os
import threading
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

from lelamp.ai_runtime import AIRuntime
from lelamp.audio.realtime_asr import RealtimeASR, TRANSCRIPTION
from lelamp.behavior.capabilities import CapabilityRegistry
from lelamp.behavior.motion import RecordedMotion
from lelamp.behavior.performance import Benchmark
from lelamp.demo_motion import JOINTS, DemoPlayer
from lelamp.intelligence.motor_intent import MotorSettings, PITCH, YAW, motor_command
from test_demo import Calibration
from test_streaming_pipeline import FakeSession
from test_llm_integration import Harness, gesture, raw, verified_profile


class MotorIntentTests(unittest.TestCase):
    def test_exact_commands(self):
        settings = MotorSettings(left=-1)
        for text, joint, delta in [
            ("往左转一点。", YAW, -3), ("大幅往右转", YAW, 6), ("再往左一点", YAW, -3),
            ("抬头", PITCH, 3), ("低头", PITCH, -3), ("大幅抬头", PITCH, 6),
            ("Please, turn your head to the left.", YAW, -3),
            ("Move a little bit to your right!", YAW, 3),
            ("Tilt your head up slightly, please.", PITCH, 3),
            ("Look   to the left a little bit.", YAW, -3),
            ("Look left!", YAW, -3), ("look down a lot", PITCH, -6),
        ]:
            command = motor_command(text, settings)
            self.assertEqual((command.joint, command.delta), (joint, delta))
        for text in ("别往左转", "抬头吗？", "如果可以就抬头", "先左转再低头", "抬头看天",
                     "don't look up", "please don't turn left", "look right and nod",
                     "if you can, look left", "move your head up?", "I said turn to the left", "look left?", "点头", "停止", "调亮一点"):
            self.assertIsNone(motor_command(text, settings))

    def test_physical_directions_and_steps(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                MotorSettings.from_env(hardware=True)
            os.environ.update(MOTOR_LEFT_SIGN="-1", MOTOR_UP_SIGN="1", MOTOR_STEP_SMALL="2")
            self.assertEqual(MotorSettings.from_env(hardware=True), MotorSettings(2, 6, -1, 1))
            for bad in ("0", "7", "nan", "-1"):
                os.environ["MOTOR_STEP_SMALL"] = bad
                with self.assertRaises(ValueError):
                    MotorSettings.from_env(hardware=True)


class MotorRuntimeTests(Harness):
    def setUp(self):
        self.profile = verified_profile()
        self.pose = dict.fromkeys(JOINTS, 1)
        self.frames = []

        def send(pose):
            self.frames.append(pose)
            self.pose.update(pose)

        self.robot = SimpleNamespace(id="test", calibration={"test": Calibration()}, is_calibrated=True,
                                     get_observation=self.pose.copy, send_action=send)
        player = DemoPlayer(self.robot, self.profile)
        registry = CapabilityRegistry(simulated=False, motion=True, profile=self.profile)
        self.tts = Mock()
        self.build(motion=RecordedMotion(player, 0.25), registry=registry, tts=self.tts)
        self.llm = Mock()
        self.runtime = AIRuntime(self.llm, registry, self.dispatcher, self.manager,
                                 fast_path=True, motor_settings=MotorSettings(left=-1),
                                 asr=Mock(), recorder=Mock(), output=Mock(), streaming_llm=True,
                                 local_speech=True, history_turns=2, benchmark=Benchmark("motor"))
        # Skip only the playback timer. Keep real trajectory generation, jobs and cancellation.
        original = player.play

        def play(*args, **kwargs):
            token = kwargs["cancel_event"]
            with patch.object(token, "wait", lambda timeout: token.is_set()):
                return original(*args, **kwargs)

        player.play = play

    def say(self, text, status="success"):
        self.runtime.asr.transcribe.return_value = text
        result = self.runtime.voice(None, 1)
        self.assertEqual(self.outcomes(result) if result.jobs else [result.status], [status])

    def test_streaming_asr_routes_thirty_final_commands(self):
        provider = RealtimeASR("wss://fake", "key", release_on_finish=True)
        self.runtime.asr = provider
        self.runtime.streaming_asr = True
        self.runtime.capture = Mock(frame_ms=20, vad=True)
        self.runtime.reflex = True
        phrases = iter(["Turn left a little bit.", "Look right!"] * 15)

        @asynccontextmanager
        async def connection(*args, **kwargs):
            async def protocol(ws, event):
                if event["type"] == "session.finish":
                    ws.push(TRANSCRIPTION + "completed", transcript=next(phrases))
                    ws.push("session.finished")
            yield FakeSession(protocol)

        with patch("lelamp.audio.realtime_asr.connection", connection):
            try:
                for index in range(30):
                    self.assertEqual(self.outcomes(self.runtime.voice(0, 1)), ["success"])
                    self.assertEqual(self.pose[YAW], 1 if index % 2 else -2)
            finally:
                provider.close()
        self.manager.close()  # Join worker callbacks before inspecting the final benchmark row.
        self.assertEqual(self.llm.mock_calls, [])
        self.assertEqual(self.tts.mock_calls, [])
        self.runtime.output.assert_any_call("ASR: 'Turn left a little bit.'")
        self.assertEqual(len(self.runtime.benchmark.rows), 30)
        for row in self.runtime.benchmark.rows:
            self.assertEqual(row["counts"]["local_intent_hit"], 1)
            self.assertNotIn("llm_requested", row["events_ms"])

    def test_adjust_repeat_read_feedback_then_llm_recording(self):
        self.say("往左转一点")
        self.assertEqual(self.pose[YAW], -2)
        self.pose[YAW] = -1.5  # Simulated feedback differs from the last goal.
        self.say("再来一点")
        self.say("抬头")
        self.assertEqual(self.pose, {**dict.fromkeys(JOINTS, 1), YAW: -4.5, PITCH: 4})
        self.assertNotIn(self.profile.neutral, self.frames)
        self.assertEqual(self.llm.mock_calls, [])
        self.assertEqual(self.tts.mock_calls, [])
        self.assertEqual(self.runtime.session.messages(), ())
        self.assertTrue(self.manager.wait_idle(2))
        metrics = self.runtime.benchmark.rows[0]["metrics"]
        for metric in ("motor_parse_ms", "asr_to_motor_command_ms", "asr_to_motor_change_ms",
                       "trajectory_preparation_ms", "motion_execution_ms"):
            self.assertIsNotNone(metrics[metric])
        self.runtime.streaming_llm = False
        self.llm.decide.return_value = raw()
        self.say("你好")
        self.assertEqual(self.pose[YAW], -4.5)
        self.frames.clear()
        self.llm.decide.return_value = raw("motion_control", [gesture()], speech="")
        self.say("表示一下同意")
        self.assertEqual(self.frames[0][YAW], -4.5)
        self.assertIn(self.profile.neutral, self.frames[1:-1])
        self.assertEqual(self.frames[-1], self.profile.neutral)
        self.say("再来一点", "rejected")
        self.say("右转")
        self.assertEqual(self.pose[YAW], 3)
        self.say("复位")
        self.assertEqual(self.pose, self.profile.neutral)
        self.say("再来一点", "rejected")

    def test_limits_and_invalid_amount_do_not_fault_or_call_cloud(self):
        self.pose[YAW] = -19
        self.say("向左转", "rejected")
        self.say("向左转90度", "rejected")
        self.assertFalse(self.frames)
        self.say("look right")
        self.assertEqual(self.pose[YAW], -16)
        self.say("停止")
        self.say("再来一点", "rejected")
        self.assertEqual(self.pose[YAW], -16)
        self.assertEqual(self.llm.mock_calls, [])

    def test_stop_mid_trajectory_and_calibration_failure(self):
        sent = threading.Event()
        send = self.robot.send_action

        def interrupt(pose):
            send(pose)
            if len(self.frames) == 4:
                self.manager.local_stop()
                sent.set()

        self.robot.send_action = interrupt
        self.say("往右转", "cancelled")
        self.assertTrue(sent.is_set())
        self.assertEqual(len(self.frames), 4)
        self.assertTrue(1 < self.pose[YAW] < 4)
        self.assertTrue(self.manager.resume())
        self.say("再来一点", "rejected")
        self.robot.is_calibrated = False
        self.say("往右转", "failed")
        self.assertEqual(len(self.frames), 4)

    def test_cloud_cannot_request_adjustments(self):
        self.assertEqual(self.submit(raw("motion_control", [
            {"type": "motor", "joint": YAW, "delta": 5}])).status, "rejected")
        self.assertFalse(self.frames)
