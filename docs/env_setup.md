# LeLamp `.env` 配置指南

本文对应仓库根目录的 [`.env.example`](../.env.example)。表里的默认值以模板为准，`留空` 表示写成 `变量名=`。开关建议使用 `true` 或 `false`。

## 先跑通所需功能

在仓库根目录执行。已有 `.env` 时直接编辑，下面的命令会保留已有文件。真实密钥只填进本机的 `.env`，该文件已被 Git 忽略。启动时，终端已导出的同名变量优先于 `.env`，修改后需要重启进程。

```bash
cd /home/lumo/lelamp_runtime
test -e .env || cp .env.example .env
```

| 想运行的功能 | 最少需要填写 | 验证命令 |
| --- | --- | --- |
| 打字和灯对话 | `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL`，保留 `LLM_ENABLED=true` | `uv run -m lelamp.demo chat --dry-run` |
| 英文语音口令 | `DASHSCOPE_API_KEY`、`ASR_BASE_URL`，保留默认 `ASR_MODEL` | `uv run -m lelamp.demo voice --dry-run --device 0` |
| 英文语音对话 | 同时填写 LLM 和 HTTP ASR 两组 | `uv run -m lelamp.demo ai --dry-run --device 0` |
| 中文语音对话 | 填写 LLM 和百炼 Key，使用实时 ASR，设 `ASR_LANGUAGE=zh` | `uv run -m lelamp.demo ai --dry-run --device 0` |
| 让灯开口说话 | 在 `chat` 或 `ai` 的基础上，选择下文的一种 TTS 配置 | 在对应模式产生一条回复 |

先运行 `uv run -m lelamp.demo devices` 查看本机设备。把示例里的 `0` 换成麦克风索引，或省略 `--device` 使用系统默认输入。语音模式按回车开始录音。预演模拟运动和灯光，仍会使用已配置的云端服务、麦克风和扬声器。真机运动步骤见 [LLM 集成指南](llm_integration.md)。

### 示例一 · 百炼北京，先跑通文本与英文语音

将下面几行更新到现有 `.env`。把 `YOUR_WORKSPACE_ID` 换成百炼业务空间 ID，把占位密钥换成该空间的模型 API Key。如果该 Key 有两个模型的权限，可以在两处填同一把。实际域名和可用模型以你的百炼控制台接口示例为准。[千问文本模型列表](https://help.aliyun.com/zh/model-studio/model-list-text-generation) · [百炼 HTTP ASR 接口](https://help.aliyun.com/zh/model-studio/qwen-asr-api-reference)

```dotenv
LLM_ENABLED=true
LLM_BASE_URL=https://YOUR_WORKSPACE_ID.cn-beijing.maas.aliyuncs.com/compatible-mode/v1
LLM_API_KEY=YOUR_MODEL_STUDIO_API_KEY
LLM_MODEL=qwen-flash

ASR_PROVIDER=bailian_http
ASR_BASE_URL=https://YOUR_WORKSPACE_ID.cn-beijing.maas.aliyuncs.com/compatible-mode/v1
DASHSCOPE_API_KEY=YOUR_MODEL_STUDIO_API_KEY
ASR_MODEL=qwen3-asr-flash
```

LLM 可以换成另一家 OpenAI 兼容服务。只需要换对应的 LLM 地址、Key 和模型 ID。语音识别继续走百炼。

### 示例二 · 切换到中文语音，并让灯播报

在示例一基础上更新下列几项。省略 `ASR_REALTIME_URL` 和 `TTS_STREAMING_URL` 的前提是还保留示例一的 `ASR_BASE_URL`，并让 `TTS_BASE_URL` 和 `TTS_API_KEY` 留空，以复用百炼业务空间的主机和 Key。`Cherry` 是所选实时模型支持的音色。[百炼实时 ASR](https://help.aliyun.com/zh/model-studio/qwen-asr-realtime-interaction-process) · [实时 TTS 音色表](https://help.aliyun.com/zh/model-studio/qwen-tts-voice-list)

```dotenv
ASR_PROVIDER=dashscope_realtime
ASR_LANGUAGE=zh

TTS_STREAMING_ENABLED=true
TTS_STREAMING_MODEL=qwen3-tts-flash-realtime
TTS_STREAMING_VOICE=Cherry
```

运行 `uv run -m lelamp.demo ai --dry-run --device 0`。默认每次固定录 4 秒，可用 `--duration` 调整。若想说完后根据停顿自动结束录音，用 `uv run --extra vad -m lelamp.demo ai --dry-run --device 0 --vad`。语音识别、LLM 生成和语音合成的流式开关可以分别设置。

## LLM · 文本理解与动作决策

| 变量 | 默认值 | 怎么填 |
| --- | --- | --- |
| `LLM_ENABLED` | `true` | `chat`、`ai` 保持开启。设为 `false` 会使这两个入口的 LLM 初始化失败。 |
| `LLM_API_KEY` | 留空 | 填 LLM 服务的密钥。无需鉴权的本地兼容服务仍需非空值，如 `local`。 |
| `LLM_BASE_URL` | 留空 | 填 Chat Completions 的 SDK 基地址，例如服务给出的 `https://你的主机/v1`。SDK 会拼接 `/chat/completions`。 |
| `LLM_MODEL` | 留空 | 填该服务实际提供、且当前账号有权调用的模型 ID。 |
| `LLM_TEMPERATURE` | `0.3` | 采样温度，代码接受 `0–2`。模型拒绝此参数时留空，客户端会省略。 |
| `LLM_MAX_TOKENS` | `512` | 模型输出上限，填正整数。若回复因长度截断而失败，可适当调高。 |
| `LLM_TIMEOUT` | `15` | LLM 超时，单位秒，填有限正数。流式生成过慢时可适当调高。 |
| `LLM_RESPONSE_FORMAT` | `text` | `text` 由提示词要求模型返回 JSON。服务明确支持 JSON 模式时，非流式可用 `json_object`。流式请求会省略此字段。 |
| `LLM_TOKEN_PARAMETER` | `max_tokens` | 按模型接口要求选 `max_tokens` 或 `max_completion_tokens`。也可留空以省略输出上限字段，此时 `LLM_MAX_TOKENS` 仍需是正整数。 |
| `LLM_STREAMING_ENABLED` | `false` | 开启后边接收边解析 LLM 的行为事件。先用默认模式跑通，再单独验证流式输出。 |
| `LLM_ACTION_FIRST_ENABLED` | `true` | 仅在流式 LLM 开启时生效。动作决策通过校验后提前调度。 |
| `TTS_INCREMENTAL_ENABLED` | `true` | 流式 LLM 和动作优先都开启时生效。收到完整的语音事件后即可提交该段语音给已配置的 TTS。 |
| `LLM_FAST_PATH_ENABLED` | `false` | 开启后，精确匹配的中英文开关灯、调亮调暗、点头或摇头口令可走本地规则。 |
| `LLM_REFLEX_ENABLED` | `false` | 开启后在终端显示本地监听、思考状态。 |
| `LLM_HISTORY_TURNS` | `0` | 保留的已完成对话轮数，范围 `0–20`。填 `0` 为单轮，想测试上下文可从 `3` 开始。历史存在当前进程内，输入 `/reset` 可清空。 |

## VAD · 检测说话开始和结束

用于 `ai` 模式。开启时安装 `vad` 额外依赖，可运行 `uv sync --extra vad`，或直接用 `uv run --extra vad …` 启动。程序仍由回车启动录音。代码和模板中的静默默认值均为 **800 毫秒**。

| 变量 | 默认值 | 怎么填 |
| --- | --- | --- |
| `VAD_ENABLED` | `false` | 想按停顿自动结束一轮录音时设为 `true`。 |
| `VAD_PROVIDER` | `webrtc` | 当前实现只接受 `webrtc`。 |
| `VAD_FRAME_MS` | `20` | 每帧时长，选 `10`、`20` 或 `30` 毫秒。 |
| `VAD_SILENCE_MS` | `800` | 讲话后连续静默多久才结束，单位毫秒。句中停顿被切断时可调高。 |
| `VAD_MIN_SPEECH_MS` | `200` | 接受为有效发言所需的最少有声时长，单位毫秒。短口令被漏掉时可小幅降低。 |
| `VAD_MAX_SPEECH_SECONDS` | `15` | 一轮讲话时限，单位秒。达到时限且未找到完整终点时，本轮会取消。 |
| `VAD_PRE_ROLL_MS` | `300` | 保留语音触发前的音频，范围 `0–2000` 毫秒。 |
| `VAD_WAIT_TIMEOUT` | `10` | 开始录音后等待说话的时限，单位秒，范围大于 `0` 且不超过 `60`。 |
| `VAD_MODE` | `1` | 检测严格度，整数 `0–3`。越高越倾向滤掉非语音，也更容易漏掉轻声。 |

静默阈值和最短有声时长都要在「3 帧到 5000 毫秒」之间。两者之和不能超过讲话时限，讲话时限加预录时长不能超过 30 秒。

## ASR · 麦克风转文字

| 变量 | 默认值 | 怎么填 |
| --- | --- | --- |
| `ASR_PROVIDER` | `bailian_http` | `ai` 模式可选 `bailian_http` 或 `dashscope_realtime`。`voice` 入口始终使用 HTTP 英文口令链路。 |
| `ASR_MODEL` | `qwen3-asr-flash` | 仅用于 HTTP，填百炼支持当前音频请求格式的模型 ID。 |
| `ASR_BASE_URL` | 留空 | HTTP ASR 必填，填同地域、同业务空间的 `/compatible-mode/v1` 基地址。实时 ASR 也可借用该地址的主机名。 |
| `DASHSCOPE_API_KEY` | 留空 | HTTP 和实时 ASR 都读取此项。填与端点匹配的百炼模型 API Key。流式 TTS 可在自己的 Key 留空时复用它。 |
| `ASR_REALTIME_MODEL` | `qwen3-asr-flash-realtime` | 实时 ASR 模型 ID。 |
| `ASR_REALTIME_URL` | 留空 | 可显式填写 `wss://你的业务空间主机/api-ws/v1/realtime`。留空时取 `ASR_BASE_URL` 的主机名，两者都未配置时使用中国内地默认主机。模型查询参数由程序添加。 |
| `ASR_LANGUAGE` | `en` | 仅用于实时 ASR。英文用 `en`，中文用 `zh`，留空由实时模型检测。HTTP 链路代码固定发送 `en`。 |
| `ASR_CHUNK_MS` | `40` | 实时上传的音频块时长，整数 `10–200` 毫秒。 |
| `ASR_CONNECT_TIMEOUT` | `10` | 实时连接超时，单位秒。 |
| `ASR_FINAL_TIMEOUT` | `5` | 实时 ASR 在音频提交后等待最终结果的超时，单位秒。 |
| `ASR_EARLY_FINAL_ENABLED` | `false` | 可选延迟优化。最终转写的条目 ID 与提交确认匹配时，可在完整的会话结束事件到达前交给 LLM。 |

两项实时 ASR 超时都须大于 0 且不超过 120 秒。HTTP ASR 超时在代码中固定为 20 秒。[百炼 HTTP ASR](https://help.aliyun.com/zh/model-studio/qwen-asr-api-reference) · [百炼实时 ASR](https://help.aliyun.com/zh/model-studio/qwen-asr-realtime-interaction-process)

## TTS · 把回复读出来

普通 TTS 先合成整段再播放，流式 TTS 收到足够音频即可边收边播。开启 `TTS_STREAMING_ENABLED` 时，程序优先选择流式后端，流式配置失败时普通运行会在终端保留文本回复。

| 普通 TTS 变量 | 默认值 | 怎么填 |
| --- | --- | --- |
| `TTS_ENABLED` | `false` | 使用普通 TTS 时设为 `true`，并保持 `TTS_STREAMING_ENABLED=false`。 |
| `TTS_PROVIDER` | 留空 | `openai` 连接兼容 `/audio/speech` 且能返回 PCM 的接口，`dashscope` 连接百炼 Qwen-Audio-TTS HTTP 接口，`mock` 模拟合成且无需音频设备或 TTS 密钥。 |
| `TTS_API_KEY` | 留空 | 普通云端 TTS 必填。用百炼时填该业务空间的模型 Key。普通模式不会自动读取 `DASHSCOPE_API_KEY`。 |
| `TTS_BASE_URL` | 留空 | 用 `openai` 时填服务提供的 SDK 基地址。用 `dashscope` 时填对应业务空间、以 `/api/v1` 结尾的 HTTPS 基地址。 |
| `TTS_MODEL` | 留空 | 填支持该接口的合成模型，百炼示例 `qwen-audio-3.1-tts-flash`。 |
| `TTS_VOICE` | 留空 | 填模型支持的音色 ID。上面百炼模型可用 `longanhuan_v3.1`。 |
| `TTS_TIMEOUT` | `15` | 普通 TTS 网络请求超时，单位秒，填有限正数。 |
| `TTS_DEVICE` | 留空 | 普通和流式共用。留空用系统默认扬声器，也可填 `devices` 输出中的扬声器索引。麦克风通过 `--device` 单独选。 |

百炼普通合成的模型、音色和基地址可对照 [Qwen-Audio-TTS HTTP 接口](https://help.aliyun.com/zh/model-studio/qwen-audio-tts-http-api)。如使用 OpenAI 官方服务，选型时核对其 [Speech API 模型和停用时间](https://developers.openai.com/api/docs/guides/text-to-speech)。

| 流式 TTS 变量 | 默认值 | 怎么填 |
| --- | --- | --- |
| `TTS_STREAMING_ENABLED` | `false` | 设为 `true` 即可使用流式后端，可让 `TTS_ENABLED` 保持 `false`。 |
| `TTS_STREAMING_PROVIDER` | `qwen_realtime` | 当前实现只接受 `qwen_realtime`。 |
| `TTS_STREAMING_MODEL` | `qwen3-tts-flash-realtime` | 填百炼实时合成模型 ID。 |
| `TTS_STREAMING_VOICE` | 留空 | 开启流式时必填，例如默认模型可用 `Cherry`。 |
| `TTS_STREAMING_URL` | 留空 | 可填 `wss://你的业务空间主机/api-ws/v1/realtime`。留空依次使用 `TTS_BASE_URL` 的主机、`ASR_BASE_URL` 的主机、中国内地默认主机。认证优先用 `TTS_API_KEY`，该项留空则用 `DASHSCOPE_API_KEY`。 |
| `TTS_INITIAL_BUFFER_MS` | `100` | 开始播放前积累的音频时长，单位毫秒。播放断续时可以调高。 |
| `TTS_MAX_BUFFER_MS` | `2000` | 播放缓冲容量上限，单位毫秒。满足 `20 ≤ 初始缓冲 ≤ 最大缓冲 ≤ 10000`。 |
| `TTS_CONNECT_TIMEOUT` | `10` | 流式 TTS 连接超时，单位秒。 |
| `TTS_STREAMING_TIMEOUT` | `30` | 流式 TTS 合成超时设置，单位秒。 |

流式 TTS 的两项超时都须大于 0 且不超过 120 秒。[实时 TTS 音色表](https://help.aliyun.com/zh/model-studio/qwen-tts-voice-list)

## 设备复用、动作和灯光

| 变量 | 默认值 | 怎么填 |
| --- | --- | --- |
| `AUDIO_REUSE_ENABLED` | `false` | 开启后跨轮次复用停止后的麦克风和流式播放设备句柄。 |
| `MOTION_CACHE_ENABLED` | `false` | 有真实运动授权并以 `--enable-motion` 启动时才会启用。复用已校验的录制轨迹数据，缓存随进程退出清空。 |
| `LIGHTING_ENABLED` | `false` | 在树莓派上使用实体 WS2812B 并完成硬件配套后设为 `true`。`--dry-run` 会使用模拟灯光。 |
| `EXPRESSION_PRESETS_ENABLED` | `false` | 开放预设的自主动作与临时灯光效果。真实运动仍取决于运动授权和本机能力。 |
| `LED_COUNT` | `64` | 按实际像素数填，允许 `1–1024`。8×8 灯板填 `64`。 |
| `LED_PIN` | `12` | 数据线的 BCM GPIO 编号，按实际接线填写。 |
| `LED_FREQ_HZ` | `800000` | 灯带信号频率，单位 Hz。仓库使用的 WS2812B 保留 `800000`。 |
| `LED_DMA` | `10` | 驱动使用的 DMA 通道，按树莓派驱动配置填写。 |
| `LED_CHANNEL` | `0` | 驱动通道，按实际 GPIO 和驱动配置填写。仓库默认 GPIO12 对应通道 `0`。 |
| `LED_INVERT` | `false` | 信号反相开关。线路带反相电路时才按驱动配置启用。 |
| `LED_MAX_BRIGHTNESS` | `128` | 实体输出亮度上限，整数 `0–255`，结合灯板和供电规格设置。 |
| `LED_COLOR` | `255,220,180` | 默认模式颜色。 |
| `LED_READING_COLOR` | `220,235,255` | 阅读模式颜色。 |
| `LED_NIGHT_COLOR` | `255,150,60` | 夜间模式颜色。 |
| `LED_GAMMA` | `1.0` | 亮度 Gamma，填有限正数。`1.0` 为线性，增大会让低亮度档的实际输出更暗。 |
| `LED_FADE_SECONDS` | `0.3` | 实体灯光渐变时间，范围 `0–30` 秒，`0` 为立即切换。 |

颜色由三个逗号分隔的 RGB 整数组成，每个分量为 `0–255`。实体 `LED_*` 配置由 WS2812 后端读取。

## 旧版 LiveKit 入口

以下四项用于仓库原来的 LiveKit 应用，例如 `main.py` 和 `smooth_animation.py`。使用 `lelamp.demo chat`、`ai` 或 `voice` 时均可留空。[仓库 LiveKit 说明](../README.md#livekit-voice-agent)

| 变量 | 默认值 | 怎么填 |
| --- | --- | --- |
| `OPENAI_API_KEY` | 留空 | 填旧版应用所用的 OpenAI API Key。 |
| `LIVEKIT_URL` | 留空 | 填 LiveKit 项目的 WebSocket URL。云端通常是 `wss://…`，自托管填自己的实例地址。 |
| `LIVEKIT_API_KEY` | 留空 | 填该 LiveKit 项目的 API Key。 |
| `LIVEKIT_API_SECRET` | 留空 | 填上述 LiveKit Key 对应的 Secret。 |

## 常见问题

- **配置改了仍像旧值。** 检查当前终端、服务或启动脚本是否已经导出同名变量。比如确认过期的是百炼 Key 后，可在当前终端执行 `unset DASHSCOPE_API_KEY`，再重新启动，让程序读取 `.env`。
- **百炼返回 401、403 或提示工作空间端点无效。** 核对是否使用模型 API Key，以及 Key、地域、业务空间和模型权限是否匹配。HTTP ASR 填 SDK 基地址，实时端点填 WebSocket 地址。[百炼错误码](https://help.aliyun.com/en/model-studio/error-code)
- **英文可识别，中文效果不对。** 用 `ai` 入口，确认 `ASR_PROVIDER=dashscope_realtime` 且 `ASR_LANGUAGE=zh`。单独设置语言不会切换 ASR 后端。
- **能看到回复但没声音。** 检查所选 TTS 开关、音色是否属于当前模型，以及 `TTS_DEVICE` 指向的扬声器。`mock` 只模拟语音任务。
