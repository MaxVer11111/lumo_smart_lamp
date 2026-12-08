"""An exact, bilingual allowlist for finalized control utterances."""

import json
import unicodedata

LIGHTS = {
    "开灯": "turn_on", "打开灯": "turn_on", "turn on the light": "turn_on",
    "关灯": "turn_off", "关闭灯": "turn_off", "turn off the light": "turn_off",
    "调亮": "increase_brightness", "调亮一点": "increase_brightness",
    "brighten the light": "increase_brightness",
    "调暗": "decrease_brightness", "调暗一点": "decrease_brightness",
    "dim the light": "decrease_brightness",
}
MOTIONS = {"点头": ("nod",), "nod": ("nod",), "摇头": ("shake", "headshake"),
           "shake your head": ("shake", "headshake")}
STOPS = {"停止", "停下", "停止动作", "stop", "stop moving"}


def local_decision(text, motions, *, enabled):
    utterance = unicodedata.normalize("NFKC", text).strip().casefold().rstrip(".!。！").rstrip()
    if utterance in STOPS:
        intent, action = "stop", {"type": "stop"}
    elif enabled and utterance in LIGHTS:
        operation = LIGHTS[utterance]
        intent, action = "light_control", {"type": "lighting", "operation": operation}
        if operation in ("increase_brightness", "decrease_brightness"):
            action["value"] = 10
    elif enabled and utterance in MOTIONS:
        names = MOTIONS[utterance]
        name = next((name for name in names if name in motions and motions[name].enabled
                     and motions[name].allow_explicit), names[0])
        intent, action = "motion_control", {"type": "motion", "name": name}
    else:
        return None
    return json.dumps({"intent": intent, "user_emotion": "neutral", "speech": "", "actions": [action]})
