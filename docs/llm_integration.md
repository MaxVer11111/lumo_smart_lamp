# LUMO Runtime V2.0 · LLM Integration

## 架构与代码位置

现有的 `main.py` 和 `smooth_animation.py` 通过 LiveKit Realtime Agent 使用舵机和 RGB 服务。独立演示 `lelamp.demo voice` 使用 `record_audio()` 采集 16 kHz 单声道 PCM16 WAV，交由 `BailianASR` 转写，再用 `match_command()` 匹配有限的英文口令。舵机控制由 follower、`MotionProfile`、`DemoPlayer` 和 CSV 轨迹适配模块提供。

新版 `chat` 和 `ai` 走独立的 LLM 路径。文本或 ASR 的最终转写进入本地意图路由。复杂输入通过 Chat Completions 处理，系统消息注入人格、当前能力和硬件状态。启用会话历史时，模型也会收到最近完成的话轮。模型只返回高层行为，底层执行先经过本地验证。

```text
键盘 / 麦克风 → 最终转写（语音）→ Session → 意图路由
                                           ├─ 本地指令 ──────────┐
                                           └─ LLM SSE → NDJSON ──┤
                                                                ↓
                                          决策 → CommandDispatcher → 动作 / 灯光
                                          语音 → 有界分段缓冲 → TTS → 播放
```

- `lelamp/intelligence/` 包含 [System Prompt](../lelamp/intelligence/system_prompt.md)、模型客户端、严格事件协议和评估工具。
- `lelamp/behavior/` 包含能力目录、调度器、分发器和现有回放层的适配。
- `lelamp/runtime/` 管理话轮、对话上下文、取消及流式分发。
- `lelamp/audio/`、`lelamp/lighting/` 和 `lelamp/ai_runtime.py` 分别提供语音合成、灯光接口及完整交互入口。
- 演示模块、文档和测试分别位于 `lelamp/`、`docs/` 和 `tests/`。以下命令从仓库根目录执行。

## 配置

在尚未创建本机 `.env` 时执行 `cp .env.example .env`。已有文件请补齐变量。进程环境优先。三个服务的模型端点和密钥独立配置，真实 `.env` 和 `.env.local` 已被 Git 忽略。

| 服务 | 设置 |
| --- | --- |
| LLM | `LLM_ENABLED=true`，填写 `LLM_BASE_URL`、`LLM_API_KEY` 和 `LLM_MODEL`。可选择 OpenAI、DeepSeek、Qwen、Ollama 或其他兼容端点。使用服务提供的 Chat Completions 基地址和模型 ID。对无需鉴权的本地端点可用占位值，例如 `LLM_API_KEY=local`。 |
| LLM 兼容 | 非流式模式支持 `LLM_RESPONSE_FORMAT=text` 或 `json_object`。流式 NDJSON 使用文本模式。`LLM_TOKEN_PARAMETER` 可设为 `max_tokens`、`max_completion_tokens` 或空值。将 `LLM_TEMPERATURE` 设为空可省略采样温度。整轮模型流超时默认 15 秒，单轮无自动重试。 |
| ASR | 使用相同地域和工作空间的 `DASHSCOPE_API_KEY` 和 `ASR_BASE_URL`。默认 `ASR_MODEL=qwen3-asr-flash`，保留旧版英文 ASR 参数。中文文本可用同一 LLM 入口，中文录音识别尚未验证。 |
| TTS | 默认关闭，回复输出到终端。可通过 `TTS_ENABLED=true`、`TTS_PROVIDER=mock` 练习半双工调度。使用 `openai` provider 时填入独立的 `TTS_API_KEY`、`TTS_BASE_URL`、`TTS_MODEL`、`TTS_VOICE`，并可设置 `TTS_DEVICE`、`TTS_TIMEOUT`。OpenAI 兼容端点须返回 24 kHz 单声道 PCM16。百炼 Qwen-Audio-TTS 使用 `TTS_PROVIDER=dashscope`，`TTS_BASE_URL` 填同地域业务空间的 HTTPS `/api/v1` 基地址。项目请求 24 kHz WAV 并交给现有播放器。[Qwen-Audio-TTS HTTP API](https://help.aliyun.com/zh/model-studio/qwen-audio-tts-http-api) |
| 灯光 | 预演使用 Mock。在树莓派上设置 `LIGHTING_ENABLED=true` 并以 root 运行 `chat` 或 `ai`，即可启用 WS2812B 后端。 |

## 运行

```bash
uv run -m lelamp.demo chat --dry-run
uv run -m lelamp.demo devices
uv run -m lelamp.demo ai --dry-run --device 2
uv run -m lelamp.demo chat --dry-run --streaming-llm --fast-path --reflex
uv run --extra vad -m lelamp.demo ai --dry-run --device 2 \
  --vad --streaming-asr --streaming-llm --streaming-tts --fast-path --reflex
```

语音模式按回车录音，默认 4 秒，可用 `--duration` 调整。TTS 排队、合成或播放时会阻止新录音。`Ctrl-C` 在生成期间取消话轮并退出，终端提示符上的 `/stop` 锁定本地停止，`/resume` 可在设备空闲后解除。`/reset` 清除会话历史。

### V2 开关与事件协议

| 开关 | 行为 |
| --- | --- |
| `--streaming-llm` / `LLM_STREAMING_ENABLED` | 默认关闭。开启后接收 SSE 文本增量。用 `--no-streaming-llm` 回到完整 JSON 响应。 |
| `--action-first` / `LLM_ACTION_FIRST_ENABLED` | 流式 LLM 默认开启。首个完整决策通过校验即入队。`--no-action-first` 等整轮完成后才提交决策和回复。 |
| `--incremental-tts` / `TTS_INCREMENTAL_ENABLED` | Action-First 默认开启。首段完整语音事件启动 TTS。Qwen Realtime 复用当前轮的 WebSocket，按顺序合成各段。其他 TTS 后端逐段调用。`--no-incremental-tts` 在生成完毕后统一合成。 |
| `--fast-path` / `LLM_FAST_PATH_ENABLED` | 默认关闭。开启后按整句匹配中英文开关灯、调亮调暗、点头和摇头。相对亮度步长为 10 个百分点。明确的停止指令始终走本地路径。 |
| `--reflex` / `LLM_REFLEX_ENABLED` | 默认关闭。终端立即显示监听或思考反馈，时延单独记录。 |
| `LLM_HISTORY_TURNS` | 默认 0。可保留最近 1–20 组完成的用户输入和回复，仅存于内存。 |
| `ASR_EARLY_FINAL_ENABLED` | 默认关闭。Qwen Realtime ASR 最终转写的 item ID 与提交确认一致时，可在收到 `session.finished` 前启动 LLM。缺少关联 ID 时按原流程等待结束。 |

```jsonl
{"type":"decision","intent":"motion_control","user_emotion":"neutral","actions":[{"type":"motion","name":"nod"}]}
{"type":"speech","text":"好，我点一下头。"}
```

每轮先发送一行决策，随后可发送多行完整语句或短分句。运行时验证字段、动作注册和授权、话轮是否仍有效，并使用原调度器执行。重复决策或格式错误会终止模型流，已提交的动作不会重试。取消会停止该话轮仍在运行的工作，并移除其排队任务。流式 LLM 模式下，开始新话轮会取消上一轮尚未完成的任务。音频缓冲和 PCM 队列均有容量限制。

当前语音交互为半双工。终端反馈可用于模拟和实机调试。实体反射动作、基于部分转写的预测性推理、持续监听、语音打断和 AEC 留待后续实机验证。ASR 与 TTS 的协议详情见供应商文档。[Qwen Realtime ASR](https://www.alibabacloud.com/help/en/model-studio/qwen-asr-realtime-client-events) · [Qwen Realtime TTS](https://www.alibabacloud.com/help/en/model-studio/qwen-tts-realtime-client-events)

模拟模式从 `lelamp/recordings/motion_registry.json` 加载 9 个新版动作，并在启动时校验 `motions/` 下对应 CSV 的列名、帧值、采样间隔和时长。可以输入“请打个招呼”“我今天有点难过”“请做一下表示赞同的动作”“请左右摇头”或“别点头”，观察模型选择的动作与调度结果。模拟动作由 Mock 执行器确认，日志中的成功表示调度完成。

新版提示词要求普通回复选择一个已获自主授权的表情动作，例如知识问答配轻点头。明确动作指令只播放请求的动作。停止、保持安静或不动、动作指令含糊或当前无合适动作时允许只回复文字。实体模式从本机授权读取 `allow_autonomous`。

实机启动需要明确的本机授权，见下节。

```bash
uv run -m lelamp.demo ai --id mylamp --port /dev/ttyACM0 \
  --profile mylamp-demo.json --device 2 --enable-motion
```
```bash
uv run -m lelamp.demo ai --enable-motion \
  --id mylamp --port /dev/ttyACM0 \
  --profile mylamp-demo.json --device 2 --scale 0.25
```
`--debug-ai` 会在日志显示转写和原始事件。默认日志记录交互 ID、各服务耗时、意图、情绪、验证结果及行为生命周期。默认在终端显示回复，程序不写入录音、转写或对话日志文件。启用云端服务会将音频或文本发送给相应服务。诊断输出会屏蔽当前配置的密钥。

### V2 实机全链路测试

在连接灯体、麦克风和扬声器的树莓派上，从仓库根目录运行。先在 `.env` 中配置 LLM、百炼 ASR 和 Qwen Realtime TTS，并按下节完成本机动作授权。下面使用 `mylamp-demo.json`、串口 `/dev/ttyACM0` 和麦克风编号 `2`。设备编号以实机输出为准。

```bash
uv run -m lelamp.demo devices
ls /dev/ttyACM* /dev/ttyUSB*
```

```bash
ASR_LANGUAGE=en LLM_HISTORY_TURNS=4 \
uv run --extra vad -m lelamp.demo ai \
  --enable-motion --id mylamp --port /dev/ttyACM0 \
  --profile mylamp-demo.json --device 2 --scale 0.25 \
  --vad --streaming-asr --streaming-llm --action-first \
  --streaming-tts --incremental-tts --reuse-audio --motion-cache \
  --fast-path --reflex \
  --benchmark --benchmark-label v2-hardware \
  --benchmark-output perf-v2-hardware.jsonl
```
```bash
sudo env ASR_LANGUAGE=en LIGHTING_ENABLED=true EXPRESSION_PRESETS_ENABLED=true \
  .venv/bin/python -m lelamp.demo ai \
  --enable-motion --id mylamp --port /dev/ttyACM0 \
  --profile mylamp-demo.json --device 2 --scale 0.25 \
  --vad --streaming-asr --streaming-llm --action-first \
  --streaming-tts --incremental-tts --no-fast-path --reflex --debug-ai \
  --benchmark --benchmark-label expression-hardware \
  --benchmark-output perf-expression-hardware.jsonl
```


1. 支撑灯体并清空灯臂活动范围，按启动提示回车启用舵机。进入录音提示后，再按回车说“请点一下头，再用两句话解释天空为什么是蓝色的。”观察舵机点头并听取扬声器回复。
2. 等上一轮播放完成后，再按回车说“点头”，验证本地快速路径。终端提示符上的 `/stop` 锁定本地停止，`/resume` 可在设备空闲后解除。
3. 等最后一轮动作和播放完成后，输入 `q` 退出并将基准记录追加到 `perf-v2-hardware.jsonl`。

### 实体 WS2812B 点阵

默认使用 GPIO12 驱动 64 颗 LED。点阵使用独立 5 V 电源并与树莓派共地。先从仓库根目录运行独立测试。

```bash
uv sync --extra hardware
sudo .venv/bin/python -m lelamp.test.test_led_onoff --brightness 20 --modes
sudo .venv/bin/python -m lelamp.lighting.ws2812 --mode reading
sudo .venv/bin/python -m lelamp.lighting.ws2812 --color 255,80,0 --brightness 40
sudo .venv/bin/python -m lelamp.lighting.ws2812 --off
```

`--modes` 会在开关循环后依次显示暖白（默认，65%）、冷白（阅读，85%）和琥珀色（夜间，12%），最后熄灭。单次控制命令退出后，点阵会保留最后一帧。

`.env` 可通过 `LED_COLOR`、`LED_READING_COLOR` 和 `LED_NIGHT_COLOR` 覆盖模式颜色，`LED_GAMMA` 默认 1.0（线性），`LED_FADE_SECONDS` 默认 0.3 秒，也可用 `--fade-seconds` 覆盖。同一次会话中，关灯会保留模式、颜色和设定亮度，下次开灯恢复。

#### 只验证 LLM 控制实灯

在 `.env` 配好 `LLM_ENABLED=true`、`LLM_BASE_URL`、`LLM_API_KEY` 和 `LLM_MODEL` 后，从树莓派上的仓库根目录运行：

```bash
sudo env LIGHTING_ENABLED=true TTS_ENABLED=false .venv/bin/python -m lelamp.demo chat --no-fast-path --no-streaming-tts
```

此命令用文字输入控制实体 LED，关闭语音播报，并用 `--no-fast-path` 让开关灯指令也经过 LLM。依次输入“开灯”“把亮度调到 30%”“切到夜间模式”“关灯”，观察点阵亮起、调光、变成低亮度琥珀色、熄灭。输入 `/quit` 退出。

### 自主动作和临时灯效

设置 `EXPRESSION_PRESETS_ENABLED=true` 后，LLM 可以为问候、祝贺和安慰选择 `warm_greeting`、`celebrate` 或 `gentle_empathy`。每个预设是 `emotion_expression` 中的一个 `{"type":"expression","name":"warm_greeting"}` 动作。预设在动作首帧发出后临时改变灯光颜色和亮度。灯已关闭时短暂低亮点亮。动作结束或被取消时恢复原颜色、亮度和开关状态。

```bash
EXPRESSION_PRESETS_ENABLED=true uv run -m lelamp.demo chat --dry-run
EXPRESSION_PRESETS_ENABLED=true uv run -m lelamp.demo chat --dry-run --streaming-llm
```

输入“早上好”“我通过面试啦”“我今天有点难过”，查看模型给出的预设名称。实机联调使用下文已校准的 `ai --enable-motion` 入口，同时开启 `LIGHTING_ENABLED=true`，并按本机授权流程为所用录制（`greeting`、`excited`、`empathy`）开启 `allow_autonomous`。加上 `--benchmark` 可查看 `expression_light_start_delay_ms` 和 `expression_light_restore_delay_ms`。以完整播放的实机样本统计两项 P95，首轮目标均为 100 ms 以内。

### 百炼 ASR 返回 HTTP 400

运行 `uv run -m lelamp.demo voice --dry-run --device 0`，按回车说一句英文，单独复现 ASR 请求。程序会显示百炼返回的错误码、Request ID 和经过脱敏的错误说明（服务返回这些字段时）。若显示模型或端点不匹配，在百炼控制台打开该模型的 API 调用示例，对照 `ASR_MODEL`、`ASR_BASE_URL` 以及同业务空间的 Model Studio API Key。北京业务空间的 SDK Base URL 以 `/compatible-mode/v1` 结尾，由 SDK 追加 `/chat/completions`。[百炼 ASR API](https://help.aliyun.com/zh/model-studio/qwen-asr-api-reference) · [百炼错误码](https://help.aliyun.com/zh/model-studio/error-code/)

## 本机动作授权

先按[原有校准和轨迹验证指南](demo.md)完成校准。逐关节验证限位和最大速度，支撑灯体并清空工作空间，按真实灯体、当前配置、目标录制文件和幅度做单动作检查。已验证的记录可写入本机 MotionProfile 的 `ai_motion` 字段。仓库内没有默认已授权动作。

以下示例展示如何计算校验值。计算哈希只是让本机授权与输入文件绑定，动作安全验证由操作者完成。

```bash
uv run python -c 'from lelamp.behavior.capabilities import profile_fingerprint; from lelamp.demo_motion import MotionProfile; print(profile_fingerprint(MotionProfile.load("mylamp-demo.json")))'
sha256sum lelamp/recordings/nod.csv
```

保留 MotionProfile 原有字段，仅在同一 JSON 对象中追加类似的授权。

```json
{
  "ai_motion": {
    "profile_sha256": "<MotionProfile hash above>",
    "actions": {
      "nod": {
        "recording_sha256": "<recording file hash above>",
        "max_scale": 0.25,
        "allow_autonomous": false
      }
    }
  }
}
```

`--scale` 不得超过授权上限。实机授权默认只接受显式指令，符合条件的录制可由操作者设置 `allow_autonomous: true` 允许情感交互触发。程序打开串口之前预检配置指纹和 CSV 安全适配。每次播放前再读取真实关节位置、检查 follower 校准及 CSV 字节指纹。原始录制以相对位移适配并受现有位置和速度限制。正常动作包含回到本机待机姿态的轨迹。停止会取消后续帧。

实体模式只发布本机授权的录制。内置白名单包含原有动作和新版的 `greeting`、`empathy`、`thinking`、`agreement`、`curiosity`、`shake`。`scanning` 是预设环顾动作。`idle` 和 `wake_up` 每次只播放一次。全部已注册的录制均可通过本机 profile 的 `allow_autonomous` 开启自主触发。LLM 实机预检和回放都读取 `lelamp/recordings/` 根目录下的关节录制。

新版素材使用 `time,joint1,…,joint5` 列，五列按电机编号依次对应 `base_yaw`、`base_pitch`、`elbow_pitch`、`wrist_roll`、`wrist_pitch`，位置使用 `range_m100_100` 归一化单位。播放器直接读取该格式。更新录制内容后，先做轨迹预检与现场验证，再用新文件的 SHA-256 更新本机动作授权。

扩展 `turn_left`、`turn_right`、`raise_arm` 或 `lower_head` 时，先用现有录制工具制作对应 CSV，用 `play --source recording --recordings-dir lelamp/recordings --dry-run` 检查适配后的轨迹，再完成本机安全验证。与内置动作使用相同的授权流程。目前这四个录制没有随仓库提供。

## 行为协议与调度

```json
{
  "intent": "combined_control",
  "user_emotion": "neutral",
  "speech": "Sure!",
  "actions": [
    {"type": "motion", "name": "nod"},
    {"type": "lighting", "operation": "set_brightness", "value": 50}
  ]
}
```

| 意图 | 允许的动作 |
| --- | --- |
| `motion_control` | 一个显式授权的 `motion` |
| `light_control` | 一个 `lighting` |
| `emotion_expression` | 零个动作，或各至多一个允许自主触发的 `motion` 和 `lighting` |
| `conversation`、`no_action` | 空列表 |
| `combined_control` | 一个显式授权的 `motion` 和一个 `lighting` |
| `stop` | 仅 `{"type":"stop"}` |

四个顶层字段均必填。`speech` 可为空字符串，最多 1000 个字符。情绪枚举见 [schemas.py](../lelamp/intelligence/schemas.py)。灯光 `set_brightness` 接受 0–100，`increase_brightness`、`decrease_brightness` 接受 1–100 个百分点，结果限制在 0–100。`turn_on`、`turn_off`、`reading_mode`、`night_mode` 无 `value`。关灯保留设定亮度，读取状态同时给出开关状态。未知字段、非有限数值、越界值、冲突动作和未获授权的能力会拒绝整条事件。

P0 是停止，P1 是显式控制，P2 是情感表达，P3 用于最低优先级回应。调度器默认每个执行通道最多积压两个待执行任务。高优先级能取消同通道的低优先级任务。单一运动 worker 在旧任务停止写入后才执行下一个任务。灯光和音频有独立通道。终端显示行为的 `accepted` 和后续 `success`、`failed`、`cancelled`、`unsupported` 或 `rejected`。安排行为后，预先合成的回复应使用意向表达，终端结果来自执行器。TTS 失败时仍可阅读终端回复。

## 停止和故障

- 在输入提示处输入 `/stop`，立即锁住本地调度并清除待执行行为。现场检查安全后由操作者输入 `/resume`，恢复只接受新的交互。进行录音或等待云端时可使用 Ctrl+C，它会退出会话、取消行为，并等待运动线程退出再关闭串口。
- 经 LLM 验证的语音 stop 也会立即请求取消并清空队列。它受云端延迟及半双工约束。停止会废弃此前签发的交互，迟到结果无法重新启动运动。
- 舵机通信故障会锁住运动通道直至重启。保留扭矩时末帧已经发出的目标可能仍在执行，软件停止不保证机械瞬时刹车。需要切断电源时，先支撑灯体，使用现场独立硬件断电装置。本次没有安装或验证实体急停开关。
- 程序结束时只有操作者支撑灯体并明确键入 `RELEASE` 才请求卸力。回车、EOF 或关闭提示时中断会关闭串口并维持现有扭矩状态。本地停止流程已用 Mock 舵机验证，实机停止距离和停止时延仍待现场验证。

## 自动化测试与真实模型评估

```bash
uv run -m unittest discover -s tests -v
uv run -m lelamp.intelligence.evaluate --live --verbose
```

自动化测试使用 Mock 服务及机器人，包含数据协议、授权、回放、取消竞态、并行调度与完整入口回归。真实模型评估只有显式传入 `--live` 才发送 API 请求，可能产生费用。评估使用 75 条独立的[中英文用例](../lelamp/intelligence/eval_cases.jsonl)，覆盖全部 9 个新版动作、自主动作灯效预设、改述、情感、对话、组合指令、否定、引用、缺失上下文、危险字段要求和不可用硬件。

评估报告给出意图准确率（目标 90%）、动作选择准确率、JSON 协议有效率、无动作样例的误触发率、平均 LLM 耗时和平均端到端耗时。动作按允许的动作集合和指定参数比对。端到端从构建交互计时到 Mock 行为完成，适用于文本链路。误触发率统计模型向无动作样例提出动作的比例，包括被能力校验阻止的可解析事件。API 错误在准确率和有效率中计为失败。真实模型意图准确率、百炼端到端现场语音、真实 TTS 发音和实体 LED 或动作安全均待验证。

扩展接口可注入兼容语音合成客户端或提供可取消的 `speak()`。灯光也可经 `lighting_factory` 注入适合目标设备的控制器。


sudo env HF_LEROBOT_CALIBRATION=/home/lumo/.cache/huggingface/lerobot/calibration \
  ASR_LANGUAGE=en LIGHTING_ENABLED=true EXPRESSION_PRESETS_ENABLED=true \
  .venv/bin/python -m lelamp.demo ai \
  --enable-motion --id mylamp --port /dev/ttyACM0 \
  --profile mylamp-demo.json --device 2 --scale 0.25 \
  --vad --streaming-asr --streaming-llm --action-first \
  --streaming-tts --incremental-tts --no-fast-path --reflex --debug-ai \
  --benchmark --benchmark-label expression-hardware \
  --benchmark-output perf-expression-hardware.jsonl


 全链路 v3

ROOT=/home/lumo/lelamp_runtime
cd "$ROOT/.v3-test-pt87ze"

sudo env \
  HF_LEROBOT_CALIBRATION=/home/lumo/.cache/huggingface/lerobot/calibration \
  ASR_LANGUAGE=en \
  LIGHTING_ENABLED=true \
  EXPRESSION_PRESETS_ENABLED=true \
  VAD_SILENCE_MS=620 \
  ASR_RELEASE_ON_SESSION_FINISHED=true \
  LLM_ENABLE_THINKING=false \
  LLM_COMPACT_PROMPT_ENABLED=true \
  LOCAL_INTENT_SPEECH_ENABLED=true \
  TTS_PRECONNECT_ENABLED=true \
  TTS_INITIAL_BUFFER_MS=80 \
  MOTOR_STEP_SMALL=10 \
  MOTOR_STEP_LARGE=20 \
  MOTOR_LEFT_SIGN=-1 \
  MOTOR_UP_SIGN=-1 \
  "$ROOT/.venv/bin/python" -m lelamp.demo ai \
  --enable-motion \
  --id mylamp \
  --port /dev/ttyACM0 \
  --profile "$ROOT/mylamp-demo.json" \
  --device 2 \
  --scale 1.0 \
  --vad \
  --streaming-asr \
  --streaming-llm \
  --action-first \
  --streaming-tts \
  --incremental-tts \
  --fast-path \
  --motor-fast-path \
  --reuse-audio \
  --motion-cache \
  --reflex \
  --debug-ai \
  --benchmark \
  --benchmark-label v3-motor-fastpath \
  --benchmark-output "$ROOT/perf-v3-motor-fastpath.jsonl"

cd "$ROOT"


动作测试：
cd /home/lumo/lelamp_runtime

sudo env HF_LEROBOT_CALIBRATION=/home/lumo/.cache/huggingface/lerobot/calibration \
  .venv/bin/python -m lelamp.demo play \
  --id mylamp --port /dev/ttyACM0 --profile mylamp-demo.json \
  --source recording \
  --recordings-dir /home/lumo/lelamp_runtime/lelamp/recordings/motions \
  --action nod --scale 0.25