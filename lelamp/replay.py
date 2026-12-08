import argparse
import csv
import time
import os

from .follower import LeLampFollowerConfig, LeLampFollower
from lerobot.utils.robot_utils import busy_wait

# 硬件舵机名映射表
JOINT_NAMES = ["base_yaw.pos", "base_pitch.pos", "elbow_pitch.pos", "wrist_roll.pos", "wrist_pitch.pos"]

def adapt_row(row):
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

def main():
    parser = argparse.ArgumentParser(description="Replay recorded actions from CSV file")
    parser.add_argument('--name', type=str, required=True, help='Name of the recording to replay')
    parser.add_argument('--port', type=str, required=True, help='Serial port for the robot')
    parser.add_argument('--id', type=str, required=True, help='ID of the robot')
    parser.add_argument('--fps', type=int, default=30, help='Frames per second for replay (default: 30)')
    args = parser.parse_args()

    robot_config = LeLampFollowerConfig(port=args.port, id=args.id)
    robot = LeLampFollower(robot_config)
    robot.connect(calibrate=False)

    try:
        # 优先从 recordings/motions/ 查找动作，找不到再查 recordings/
        base_dir = os.path.dirname(__file__)
        csv_filename = f"{args.name}.csv"
        csv_path = os.path.join(base_dir, "recordings", "motions", csv_filename)
        if not os.path.exists(csv_path):
            csv_path = os.path.join(base_dir, "recordings", csv_filename)

        with open(csv_path, 'r', encoding='utf-8') as csvfile:
            csv_reader = csv.DictReader(csvfile)
            actions = list(csv_reader)
    
        print(f"Replaying {len(actions)} actions from {csv_path}")
    
        for row in actions:
            t0 = time.perf_counter()
        
            action = adapt_row(row)
            if action:
                robot.send_action(action)
        
            busy_wait(1.0 / args.fps - (time.perf_counter() - t0))
    
    finally:
        robot.disconnect()

if __name__ == "__main__":
    main()