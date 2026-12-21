import os
import csv
import time
import threading
from typing import Any, List, Dict, Optional, Tuple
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


class AnimationService:
    def __init__(self, port: str, lamp_id: str, fps: int = 30, duration: float = 5.0, idle_recording: str = "idle"):
        self.port = port
        self.lamp_id = lamp_id
        self.fps = fps
        self.duration = duration
        self.idle_recording = idle_recording
        self.robot_config = LeLampFollowerConfig(port=port, id=lamp_id)
        self.robot: LeLampFollower = None
        # 优先指向 recordings/motions 作为权威动作库
        motions_dir = os.path.join(os.path.dirname(__file__), "..", "..", "recordings", "motions")
        if os.path.exists(motions_dir):
            self.recordings_dir = motions_dir
        else:
            self.recordings_dir = os.path.join(os.path.dirname(__file__), "..", "..", "recordings")
        
        # State management
        self._recording_cache: Dict[str, List[Dict[str, float]]] = {}
        self._current_state: Optional[Dict[str, float]] = None
        self._current_recording: Optional[str] = None
        self._current_frame_index: int = 0
        self._current_actions: List[Dict[str, float]] = []
        self._interpolation_frames: int = 0
        self._interpolation_target: Optional[Dict[str, float]] = None
        
        # Custom event handling
        self._running = threading.Event()
        self._event_queue = []
        self._event_lock = threading.Lock()
        self._event_thread: Optional[threading.Thread] = None
    
    def start(self):
        self.robot = LeLampFollower(self.robot_config)
        self.robot.connect(calibrate=False)
        print(f"Animation service connected to {self.port}")
        
        # Start event processing thread
        self._running.set()
        self._event_thread = threading.Thread(target=self._event_loop, daemon=True)
        self._event_thread.start()
        
        # Initialize with idle recording via self dispatch
        self.dispatch("play", self.idle_recording)

    def stop(self, timeout: float = 5.0):
        # Stop event processing
        self._running.clear()
        if self._event_thread and self._event_thread.is_alive():
            self._event_thread.join(timeout=timeout)
            if self._event_thread.is_alive():
                raise RuntimeError("Animation worker has not stopped; serial port remains open")
        
        if self.robot:
            self.robot.disconnect()
            self.robot = None
    
    def dispatch(self, event_type: str, payload: Any):
        """Dispatch an event - same interface as ServiceBase"""
        if not self._running.is_set():
            print(f"Animation service is not running, ignoring event {event_type}")
            return
        
        with self._event_lock:
            self._event_queue.append((event_type, payload))
    
    def _event_loop(self):
        """Custom event loop that supports interruption"""
        while self._running.is_set():
            # Check for events
            with self._event_lock:
                if self._event_queue:
                    event_type, payload = self._event_queue.pop(0)
                else:
                    event_type, payload = None, None
            
            if event_type:
                try:
                    self.handle_event(event_type, payload)
                except Exception as e:
                    print(f"Error handling event {event_type}: {e}")
            
            # Continue current playback
            self._continue_playback()
            
            time.sleep(1.0 / self.fps)  # Frame rate timing
    
    def handle_event(self, event_type: str, payload: Any):
        if event_type == "play":
            self._handle_play(payload)
        else:
            print(f"Unknown event type: {event_type}")
    
    def _handle_play(self, recording_name: str):
        """Start playing a recording with interpolation from current state"""
        if not self.robot:
            print("Robot not connected")
            return
        
        # Load the recording
        actions = self._load_recording(recording_name)
        if actions is None:
            return
        
        print(f"Starting {recording_name} with interpolation")
        
        # Set up new playback
        self._current_recording = recording_name
        self._current_actions = actions
        self._current_frame_index = 0
        
        # If we have a current state, set up interpolation to the first frame
        if self._current_state is not None:
            self._interpolation_frames = int(self.duration * self.fps)
            self._interpolation_target = actions[0]
        else:
            self._interpolation_frames = 0
            self._interpolation_target = None
    
    def _continue_playback(self):
        """Continue current playback - called every frame"""
        if not self._current_recording or not self._current_actions:
            return
        
        try:
            # Handle interpolation to first frame
            if self._interpolation_frames > 0 and self._interpolation_target is not None:
                progress = 1.0 - (self._interpolation_frames / (self.duration * self.fps))
                progress = max(0.0, min(1.0, progress))
                
                interpolated_action = {}
                for joint in self._interpolation_target.keys():
                    current_val = self._current_state.get(joint, 0)
                    target_val = self._interpolation_target[joint]
                    interpolated_action[joint] = current_val + (target_val - current_val) * progress
                
                self.robot.send_action(interpolated_action)
                self._current_state = interpolated_action.copy()
                self._interpolation_frames -= 1
                return
            
            # Play current frame
            if self._current_frame_index < len(self._current_actions):
                action = self._current_actions[self._current_frame_index]
                self.robot.send_action(action)
                self._current_state = action.copy()
                self._current_frame_index += 1
            else:
                # Recording finished
                if self._current_recording != self.idle_recording:
                    idle_actions = self._load_recording(self.idle_recording)
                    if idle_actions is not None and len(idle_actions) > 0:
                        self._current_recording = self.idle_recording
                        self._current_actions = idle_actions
                        self._current_frame_index = 0
                        if self._current_state is not None:
                            self._interpolation_frames = int(self.duration * self.fps)
                            self._interpolation_target = idle_actions[0]
                else:
                    self._current_frame_index = 0
                    
        except Exception as e:
            print(f"Error in playback: {e}")
            self._current_recording = None
            self._current_actions = []
            self._current_frame_index = 0
    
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
    
    def _load_recording(self, recording_name: str) -> Optional[List[Dict[str, float]]]:
        """Load a recording from cache or file"""
        if recording_name in self._recording_cache:
            return self._recording_cache[recording_name]
        
        csv_filename = f"{recording_name}.csv"
        csv_path = os.path.join(self.recordings_dir, csv_filename)
        
        # 兼容备用路径
        if not os.path.exists(csv_path):
            fallback_dir = os.path.join(os.path.dirname(__file__), "..", "..", "recordings")
            csv_path = os.path.join(fallback_dir, csv_filename)
        
        if not os.path.exists(csv_path):
            print(f"Recording not found: {csv_path}")
            return None
        
        try:
            with open(csv_path, 'r', encoding='utf-8') as csvfile:
                csv_reader = csv.DictReader(csvfile)
                actions = []
                for row in csv_reader:
                    action = adapt_row(row)
                    if action:
                        actions.append(action)
            
            self._recording_cache[recording_name] = actions
            return actions
            
        except Exception as e:
            print(f"Error loading recording {recording_name}: {e}")
            return None