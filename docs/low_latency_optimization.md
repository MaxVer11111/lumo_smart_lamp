# LUMO 低延迟语音链路

## V3 运行配置

在本地 `.env` 中使用以下配置，保留原模型、地址、密钥和音色。重启运行进程后生效。启动命令中的显式选项优先，`.env.example` 保留了兼容旧版本的默认值。

```dotenv
VAD_ENABLED=true
VAD_FRAME_MS=20
VAD_SILENCE_MS=620
VAD_MODE=1
ASR_PROVIDER=dashscope_realtime
ASR_RELEASE_ON_SESSION_FINISHED=true
LLM_STREAMING_ENABLED=true
LLM_ACTION_FIRST_ENABLED=true
LLM_FAST_PATH_ENABLED=true
LOCAL_INTENT_SPEECH_ENABLED=true
LLM_ENABLE_THINKING=false
LLM_COMPACT_PROMPT_ENABLED=true
TTS_STREAMING_ENABLED=true
TTS_INCREMENTAL_ENABLED=true
TTS_PRECONNECT_ENABLED=true
TTS_PRECONNECT_TIMEOUT_MS=3000
TTS_INITIAL_BUFFER_MS=80
AUDIO_REUSE_ENABLED=true
MOTION_CACHE_ENABLED=true
```

- 端点检测用 20 ms 帧。仓库的句中停顿用例包含 600 ms 静默，400、500、600 ms 都会丢掉后半句。620 ms 是该用例通过的最短整帧阈值。现场有截断时恢复 800 ms。中英文路由都已支持，实时识别语言由 `ASR_LANGUAGE` 控制。
- 实时 ASR 在收到合法最终文本、完成上传和收到 `session.finished` 后交付文本。连接在后台关闭。把 `ASR_RELEASE_ON_SESSION_FINISHED` 设为 false 可恢复等待关闭。缺少提交 ID 时不会仅凭部分识别结果启动动作。
- 本地路由只匹配完整的最终命令。中英文开关灯、英语单复数、亮度增减、点头、摇头和唤醒仍通过原调度器校验。启用 `LOCAL_INTENT_SPEECH_ENABLED` 后会同时提交简短确认给在线 TTS，停止命令保持静默。`--no-fast-path` 可恢复云端路由，停止命令始终本地处理。动作仍需已注册并获得本机授权。
- 模型开关 `LLM_ENABLE_THINKING` 支持 auto、true、false。auto 不传扩展参数。部署拒绝参数时恢复 auto，不自动重试。关闭 `LLM_COMPACT_PROMPT_ENABLED` 恢复完整提示词。
- 云端路径在模型请求前发起单轮 TTS 预连接。只在行为通过校验后提交文本。预连接失败会按需建连，合成中断不会重放。关闭 `TTS_PRECONNECT_ENABLED` 恢复按需建连。卡顿时先恢复 100 ms 音频缓冲，检查 `tts_rebuffers` 和 `tts_device_underruns`。

## V3 复测

```bash
.venv/bin/python -m unittest discover -s tests
.venv/bin/python -m lelamp.intelligence.benchmark --live --samples 6 --output perf-new-llm.jsonl
.venv/bin/python -m lelamp.demo ai --dry-run --vad --streaming-asr --streaming-llm \
  --action-first --incremental-tts --streaming-tts --fast-path --reuse-audio \
  --benchmark --benchmark-label v3-preview --benchmark-output perf-new-preview.jsonl
.venv/bin/python -m lelamp.behavior.performance perf-v3-llm-ab.jsonl --baseline L0
```

模型测试使用当前部署，按 L0 原提示词、L1 极简纯文本、L2 关闭思考、L3 精简提示词、L4 精简提示词且关闭思考分组。每组独立客户端。L1 仅测响应速度。加 `--groups L4 --samples 31` 可单测最终配置。模型测试会产生在线请求，`--eval-cases` 会将仓库行为用例发到外部部署，仅在获准后使用。普通延迟测试只发送固定合成样例。性能 JSONL 只存元数据，调试日志可能包含语音文本。

硬件复测沿用已验证的原硬件启动参数，追加 `--benchmark --benchmark-label v3-hardware --benchmark-output perf-new-hardware.jsonl`。同一环境每轮只改一个开关，分别统计 5 次冷启动和至少 30 次热运行。退出后查看 JSONL。每次进程中的第一轮标为 cold。分组里的 local 和 cloud 是同一批记录的路由子集，请勿重复计数。

| 指标 | 含义 |
|---|---|
| last_partial_to_endpoint_ms、vad_silence_reset_count | 最后部分转写到端点的间隔和静默重置次数。转写晚于端点时前者为空 |
| asr_session_finish_to_release_ms、asr_cleanup_ms | 会话确认到交付、会话确认到后台清理完成，两者可以重叠 |
| llm_http_headers_ms、llm_first_chunk_ms、llm_first_reasoning_ms、llm_first_content_ms | 从提交模型 HTTP 请求到各事件的耗时，不记录推理内容 |
| llm_prompt_build_ms、llm_prompt_tokens | 提示词生成耗时和服务端上报的输入长度 |
| tts_connect_ms、tts_session_init_ms、tts_synthesis_ms | 连接、会话初始化和首段文本提交到 PCM 的分段耗时 |
| tts_text_to_pcm_ms | 含调度等待，适合比较预连接效果 |
| first_light_latency_ms、light_applied_latency_ms | 灯光任务开始和直接灯光控制成功完成，均相对最后有声帧 |
| first_motion_command_latency_ms、first_audio_output_latency_ms | 首条运动指令和首个音频回调输出，均相对最后有声帧 |

## 2026-12-15 复测记录

[五组初测](../perf-v3-llm-ab.jsonl) 各 6 次。首字 P50 分别为 4161、1391、583、4386、681 ms。L2 有 1 次非法决策。[初版 L4 复测](../perf-v3-llm-before-fix.jsonl) 发现 5 次决策错误，复现了 conversation 搭配动作的冲突，随后补充意图和动作配对约束。[最终 L4](../perf-v3-llm-final.jsonl) 的 5 次新客户端和 30 次热请求全部通过样例校验。热请求首字 P50 为 516 ms，P95 为 608 ms。样例重复使用，不能替代完整语义评测。

[合成语音全链路](../perf-v3-synthetic.jsonl) 使用真实云端 ASR、模型和 TTS，输入由语音合成生成，按 20 ms 实时送入 VAD。输出使用模拟扬声器，灯光和运动为模拟设备。按测试顺序统计如下。

| 输入 | 开始灯光控制 | 首声 |
|---|---:|---:|
| Turn on the lights. | 843 ms | 1325 ms |
| Hello. | — | 2535 ms |
| Turn off the light. | 803 ms | 1274 ms |
| I'm feeling tired. | — | 2263 ms |

这四轮中 ASR 后台清理耗时 252～256 ms，文本交付等待约 1 ms 以内。两次云端对话均复用本轮预连接。设备缓冲对照使用 20 ms 模拟播放周期，100、80、60 ms 各两轮均未触发重缓冲。真实扬声器、现场噪声和长句稳定性仍需硬件验证。

## V1.1 链路说明

原链路依次等待固定录音、完整 WAV 上传及识别、完整 TTS 合成及下载。V1.1 允许录音和 ASR 上传并行，并在收到足够 PCM 后启动播放。行为分发继续以完整 LLM JSON 通过协议和能力校验为前提。LLM 客户端、模型配置、System Prompt、能力注入和单轮无状态请求沿用 V1.0。

```text
麦克风 ── PCM 帧 ── 本地 VAD 或固定时长 ── Qwen 实时 ASR
                     └─ 内存 WAV ── Bailian HTTP ASR
                                             ↓
                                  完整最终转写 → LLM
                                              ↓
                              JSON → Command Dispatcher
                                              ↓
                                     Behavior Manager
                            ┌─────────────────┼─────────────────┐
                          运动线程          灯光线程          音频线程
                            ↓                 ↓                 ↓
                       MotionProfile         LED       TTS → 有界 PCM → 扬声器
```

## 运行

以下命令从仓库根目录执行。沿用现有 `.env` 的 LLM 设置，按 [配置示例](../.env.example) 补充所用语音服务的设置。按回车开始一轮录音。

```bash
uv run -m lelamp.demo devices
uv run -m lelamp.demo ai --dry-run --device 0
uv run --extra vad -m lelamp.demo ai --dry-run --device 0 --vad
uv run --extra vad -m lelamp.demo ai --dry-run --device 0 \
  --vad --streaming-asr --streaming-tts
uv run --extra vad -m lelamp.demo ai --dry-run --device 2 \
  --vad --streaming-asr --streaming-tts --reuse-audio
```

`--no-vad`、`--no-streaming-asr`、`--no-streaming-tts`、`--no-reuse-audio` 和 `--no-motion-cache` 覆盖环境变量，方便对照测试。可单独开启流式 ASR 并配合固定录音。固定录音使用 `--duration`，VAD 使用自己的讲话、静默和等待阈值。

实体运动仍需明确指定 `--enable-motion --id … --port … --profile …`，提供当前本机授权并完成启动确认。授权后可独立开启 `--motion-cache`。`--dry-run` 使用模拟运动，仍可调用配置的云服务和实际语音设备。校准与控制命令见 [V1.0 集成指南](llm_integration.md)。

## 语音设置

| 项目 | 设置 |
| --- | --- |
| VAD | `VAD_ENABLED=true` 或 `--vad`。默认使用 20 ms WebRTC 帧，连续 3 帧触发开始，保留约 300 ms 预录音，至少 200 ms 有声帧，连续 800 ms 静默结束（V3 本地候选为 620 ms）。无有效语音或达到上限仍无完整端点时取消本轮。 |
| ASR | `ASR_PROVIDER=dashscope_realtime` 或 `--streaming-asr`。默认模型为 `qwen3-asr-flash-realtime`，使用 `DASHSCOPE_API_KEY` 和 `ASR_REALTIME_URL`。地址为空时取 `ASR_BASE_URL` 的主机，未配置则取中国内地默认主机。用 `ASR_LANGUAGE=en`、`zh` 或空值设置语言。 |
| 流式 TTS | `TTS_STREAMING_ENABLED=true` 或 `--streaming-tts`。配置 `TTS_STREAMING_VOICE` 为所选模型支持的音色，默认模型为 `qwen3-tts-flash-realtime`。使用 `TTS_API_KEY`，缺省时使用 `DASHSCOPE_API_KEY`。可为 TTS 单独设置 `TTS_STREAMING_URL`；缺省时依次取 `TTS_BASE_URL`、`ASR_BASE_URL` 的主机和中国内地默认主机。 |
| 原有 TTS | `TTS_ENABLED=true` 并配置 `TTS_PROVIDER=openai`、`dashscope` 或 `mock`。关闭流式 TTS 后使用此组设置。 |
| 设备复用 | `AUDIO_REUSE_ENABLED=true` 或 `--reuse-audio`。轮次之间保留已经停下的输入设备句柄与流式输出设备句柄。设备出错后释放，下次重新打开。 |

在百炼控制台核对同一地域的 API Key、模型和主机。实时 WebSocket 使用 `wss://<host>/api-ws/v1/realtime`。具体事件定义见 [Qwen 实时 ASR 协议](https://help.aliyun.com/en/model-studio/qwen-asr-realtime-interaction-process) 和 [Qwen 实时 TTS 协议](https://www.alibabacloud.com/help/en/model-studio/interactive-process-of-qwen-tts-realtime-synthesis)。

WebRTC VAD 的起点和终点由音频帧估计。现场检查低音量、句中停顿、风扇及舵机噪声。若否定或后半句被切断，增大 `VAD_SILENCE_MS` 后用相同语料复测。半双工期间，TTS 排队、合成或播放会阻止新的普通录音。

如果录满等待时间仍提示无有效语音，日志会列出输入设备、最强 PCM16 电平、VAD 模式和最佳候选的有声时长。若电平接近零，先用 `uv run -m lelamp.demo devices` 核对输入设备和麦克风增益。若有可见电平但最佳候选持续过短，可以在原启动命令前加 `VAD_MODE=1 VAD_SILENCE_MS=800`。模式 1 是新默认值，模式 3 对非语音的过滤最严格。

## 并行、资源与停止

- ASR 每轮使用一个 WebSocket 会话，分批发送 16 kHz 单声道 PCM16。局部转写可用 `--debug-ai` 查看。每轮使用独立连接并只提交一次。客户端提交后，只有收齐最终转写和 `session.finished` 才进入 LLM。如果提交确认和最终结果都带有对话项 ID，二者必须一致。缺少确认事件或 ID 时，仍需满足完整的会话结束条件。连接建立阶段的暂时性 I/O 失败可重试一次。途中断线、溢出、超时或取消会丢弃本轮，下次录音建立新会话。
- Qwen TTS 接收经验证的完整文本，以 24 kHz 单声道 PCM16 播放，默认缓冲至少 100 ms 后启动。网络消费落后时降速读取，播放欠载时补静音并重新积累缓冲。合成失败会保留终端回复，避免自动重播一段可能已输出的语音。
- 实时服务在 `session.finish` 后结束会话。连接在同一轮任务内复用，下一轮使用独立的会话。DashScope 非流式 TTS 复用持久的 HTTP 合成客户端和签名下载连接池，退出时关闭。签名下载使用 TLS 且独立于合成鉴权，不跟随重定向。
- 运动、灯光、音频沿用各自的执行线程。队列提交保留显式动作优先级，较新的同优先级语音可替代过时语音，较新自主动作可替代排队中的旧自主动作。舵机依然只有一个写入线程。
- 动作缓存复用已验证的相对录制数据。缓存键包含 CSV 哈希、MotionProfile 和校准指纹、有效限位、Scale 与 FPS。每次物理播放仍检查当前动作授权、CSV 哈希、实际校准和关节位置，并重新生成和验证前后衔接。缓存只存在于当前进程。
- 本地 `/stop` 在终端输入状态锁定停止，Ctrl+C 可在录音和云请求期间触发本地取消和退出。两者均由本机处理。语音停止仍依赖 ASR 与 LLM。句中停顿、断网、丢帧或坏 JSON 的测试见 [基准与回归](performance_benchmark.md)。

## V3 语音微调舵机

在原有 V3 的 `lelamp.demo ai` 命令中保留 `--fast-path`，追加 `--motor-fast-path`。
也可以同时启用 `LLM_FAST_PATH_ENABLED=true` 和 `MOTOR_FAST_PATH_ENABLED=true`。
`--no-motor-fast-path` 可单独关闭微调。运行时仍需原有的 ASR 和 LLM 配置。
中文实时识别用 `ASR_LANGUAGE=zh`，中英混用时设置 `ASR_LANGUAGE=`。
如果用 `sudo env` 启动，在该命令中传入这些变量，替换已有的 `ASR_LANGUAGE=en`。

真机沿用 `--enable-motion`、原始配置、校准校验和启动确认。先按
[单关节 jog 测试](demo.md) 验证方向与可用行程。以下两项必须按本机实际方向设置。

| 环境变量 | 正向 jog 的关节 | 设为 1 的条件 | 设为 -1 的条件 |
|---|---|---|---|
| `MOTOR_LEFT_SIGN` | `base_yaw.pos` | 向左转 | 向右转 |
| `MOTOR_UP_SIGN` | `wrist_pitch.pos` | 抬头 | 低头 |

`MOTOR_STEP_SMALL` 默认 3，`MOTOR_STEP_LARGE` 默认 6，单位与 profile 归一化位置相同。
初次验证可将两者都设为 1。录制动作的 `--scale` 不缩放微调步长。
目标超出关节 limits 时整条拒绝，不会自动缩小步长。软件限位无法检测机械碰撞。

| 指令示例 | 行为 |
|---|---|
| 往左转一点、再往右一点、look left、turn left a little bit | 从实测位置调节底座 |
| 抬头、往下看、look up | 只调节灯头俯仰 |
| 大幅往左转、大幅抬头、look down a lot | 使用大步长 |
| 再来一点、a little more | 重复最近一次成功微调，运动未结束时拒绝 |
| 回正、复位、reset position | 平滑回到原始 neutral |

启用 `--reflex` 后终端显示 `ASR:` 和最终识别文本。日志中 `route=motor` 表示进入舵机分支，
`route=llm motor_fast_path=miss` 表示识别文本未命中本地规则。
微调只处理 ASR 最终文本，命中后跳过当轮 LLM、TTS 和对话历史。
普通对话和灯光指令不改变姿态。后续点头、摇头或 LLM 调用的录制动作仍先回到原始 neutral，
动作完成后再回 neutral。停止、复位、其他运动或执行失败会清除可重复的调节。
沿用原有按回车录音方式和退出时的扭矩处理。

从仓库根目录验证 V3 副本，无需设备或云端请求。

```bash
cd .v3-test-pt87ze
../.venv/bin/python -m unittest discover -s ../tests -p test_motor_fast_path.py
```

启用 `--benchmark` 后筛选带 `motor_parsed` 事件的成功调节。
`motor_parse_ms` 记录本地解析，`trajectory_preparation_ms` 记录轨迹生成。
`asr_to_motor_command_ms` 记录 ASR 最终文本到首帧写入的时间，首帧通常是起点。
`asr_to_motor_change_ms` 记录到首个不同于起点的指令，`motion_execution_ms` 记录首帧到任务结束。
这些指标不测量物理到位时间。
