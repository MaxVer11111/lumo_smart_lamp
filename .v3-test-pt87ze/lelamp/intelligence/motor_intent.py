"""Local-only voice adjustments. Never deserialize motor commands from LLM output."""

import os
import re
import unicodedata
from dataclasses import dataclass

YAW = "base_yaw.pos"
PITCH = "wrist_pitch.pos"


@dataclass(frozen=True)
class MotorCommand:
    operation: str
    joint: str = ""
    delta: float = 0


@dataclass(frozen=True)
class MotorSettings:
    small: float = 3
    large: float = 6
    left: int = 1
    up: int = 1

    @classmethod
    def from_env(cls, *, hardware):
        default = "" if hardware else "1"

        def sign(key):
            value = os.getenv(key, default).strip()
            if value not in ("1", "+1", "-1"):
                raise ValueError(f"Set {key} to 1 or -1 after verifying physical direction")
            return int(value)

        small = float(os.getenv("MOTOR_STEP_SMALL", "3"))
        large = float(os.getenv("MOTOR_STEP_LARGE", "6"))
        if not 0 < small <= large <= 100:
            raise ValueError("Require 0 < MOTOR_STEP_SMALL <= MOTOR_STEP_LARGE <= 100")
        return cls(small, large, sign("MOTOR_LEFT_SIGN"), sign("MOTOR_UP_SIGN"))


_DIRECTIONS = {
    "左": (YAW, 1), "右": (YAW, -1), "上": (PITCH, 1), "下": (PITCH, -1),
    "抬头": (PITCH, 1), "低头": (PITCH, -1),
    "left": (YAW, 1), "right": (YAW, -1), "up": (PITCH, 1), "down": (PITCH, -1),
}
_ZH = re.compile(
    r"再?(大幅)?(?:[往向]?([左右])(?:转|看|调)|[往向]([上下])(?:看|调)|"
    r"[往向]?([左右上下])(?=一点|一些)|(抬头|低头))(一点|一些)?"
)
_EN = re.compile(
    r"(?:look|(?:turn|move|tilt|rotate)(?: your head)?) "
    r"(?:(a little(?: bit)?|slightly|a lot) )?(?:to (?:the |your )?)?"
    r"(left|right|up|down)(?: (a little(?: bit)?|slightly|a lot))?"
)


def motor_command(text, settings):
    phrase = unicodedata.normalize("NFKC", text).strip().casefold().rstrip(".!。！").strip()
    phrase = " ".join(phrase.split())
    phrase = re.sub(r"^please,? |,? please$", "", phrase)
    if phrase in ("回正", "复位", "回到初始位置", "reset position", "reset your position", "return to neutral"):
        return MotorCommand("neutral")
    if phrase in ("再来一点", "再来一些", "a little more"):
        return MotorCommand("repeat")
    if match := _ZH.fullmatch(phrase):
        large, horizontal, vertical, short, head, small = match.groups()
        if large and small:
            return MotorCommand("invalid")
        key = horizontal or vertical or short or head
    elif match := _EN.fullmatch(phrase):
        before, key, after = match.groups()
        if before and after:
            return MotorCommand("invalid")
        large = (before or after) == "a lot"
    elif re.fullmatch(r"(?:再?[往向]?[左右上下](?:转|看|调)|抬头|低头|(?:look|turn) (?:left|right|up|down) )"
                      r"\s*[-+\d.零一二三四五六七八九十百两]+\s*(?:度|格|°|degrees?)?", phrase):
        return MotorCommand("invalid")
    else:
        return None
    joint, direction = _DIRECTIONS[key]
    sign = settings.left if joint == YAW else settings.up
    return MotorCommand("relative", joint, sign * direction * (settings.large if large else settings.small))
