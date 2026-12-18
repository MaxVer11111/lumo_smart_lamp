import os
import csv
import time
from typing import Any, List
from ..base import ServiceBase
from lelamp.follower import LeLampFollowerConfig, LeLampFollower

JOINT_NAMES = ["base_yaw.pos", "base_pitch.pos", "elbow_pitch.pos", "wrist_roll.pos", "wrist_pitch.pos"]

def adapt_row(row: dict) -> dict:
    """自适应转换：支持 joint1..joint5 和 *.pos 两种表头"""
    action = {}
    if "joint1" in row:
        for idx, joint_name in enumerate(JOINT_NAMES, start=1):
            key = f"joint{idx}"
            if key in row and row[key] != "":
                action[joint_name] = float(row[key])
    else:
        for key, value in row.items():
            if key.endswith(".pos") and value != "":
                action[key] = float(value)
    return action


class MotorsService(ServiceBase):
    def __init__(self, port: str, lamp_id: str, fps: int = 30):
        super().__init__("motors")
        self.port = port
        self.lamp_id = lamp_id
        self.fps = fps
        self.robot_config = LeLampFollowerConfig(port=port, id=lamp_id)
        self.robot: LeLampFollower = None
        # 优先指向 recordings/motions 作为权威动作库
        motions_dir = os.path.join(os.path.dirname(__file__), "..", "..", "recordings", "motions")
        if os.path.exists(motions_dir):
            self.recordings_dir = motions_dir
        else:
            self.recordings_dir = os.path.join(os.path.dirname(__file__), "..", "..", "recordings")
    
    def start(self):
        if self.is_running:
            return
        self.robot = LeLampFollower(self.robot_config)
        self.robot.connect(calibrate=False)
        super().start()
        self.logger.info(f"Motors service connected to {self.port}")

    def stop(self, timeout: float = 5.0):
        super().stop(timeout)
        if self._worker_thread and self._worker_thread.is_alive():
            raise RuntimeError("Motor worker has not stopped; refusing to close its serial port")
        if self.robot:
            self.robot.disconnect()
            self.robot = None
    
    def handle_event(self, event_type: str, payload: Any):
        if event_type == "play":
            self._handle_play(payload)
        else:
            self.logger.warning(f"Unknown event type: {event_type}")
    
    def _handle_play(self, recording_name: str):
        """Play a recording by name"""
        if not self.robot:
            self.logger.error("Robot not connected")
            return
        
        csv_filename = f"{recording_name}.csv"
        csv_path = os.path.join(self.recordings_dir, csv_filename)
        
        # 备用路径回退
        if not os.path.exists(csv_path):
            fallback_dir = os.path.join(os.path.dirname(__file__), "..", "..", "recordings")
            csv_path = os.path.join(fallback_dir, csv_filename)
        
        if not os.path.exists(csv_path):
            self.logger.error(f"Recording not found: {csv_path}")
            return
        
        try:
            with open(csv_path, 'r', encoding='utf-8') as csvfile:
                csv_reader = csv.DictReader(csvfile)
                actions = list(csv_reader)
            
            self.logger.info(f"Playing {len(actions)} actions from {recording_name}")
            
            for row in actions:
                if self._stop_event.is_set():
                    break
                t0 = time.perf_counter()
                
                # 自适应提取 action 数据
                action = adapt_row(row)
                if action:
                    self.robot.send_action(action)
                
                sleep_time = 1.0 / self.fps - (time.perf_counter() - t0)
                if sleep_time > 0:
                    self._stop_event.wait(sleep_time)
            
            self.logger.info(f"Finished playing recording: {recording_name}")
            
        except Exception as e:
            self.logger.error(f"Error playing recording {recording_name}: {e}")
    
    def get_available_recordings(self) -> List[str]:
        """Get list of recording names available for this lamp ID"""
        if not os.path.exists(self.recordings_dir):
            return []
        
        recordings = []
        suffix = f".csv"
        
        for filename in os.listdir(self.recordings_dir):
            if filename.endswith(suffix):
                recording_name = filename[:-len(suffix)]
                recordings.append(recording_name)
        
        return sorted(recordings)