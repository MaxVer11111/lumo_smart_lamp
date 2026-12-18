"""Streaming and non-streaming OpenAI-compatible Chat Completions."""

import asyncio
import math
import os
from contextlib import asynccontextmanager, nullcontext

from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI, OpenAI

from ..behavior.performance import current_trace, mark
from .prompts import system_prompt


class LLMError(RuntimeError):
    pass


class LLMClient:
    def __init__(self, *, client=None, async_client=None, model=None, temperature=0.3, max_tokens=512,
                 timeout=15, response_format="text", token_parameter="max_tokens",
                 thinking="auto", compact=False):
        if not model or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Set LLM_MODEL and a positive finite LLM_TIMEOUT")
        if temperature is not None and not 0 <= temperature <= 2:
            raise ValueError("LLM_TEMPERATURE must be between 0 and 2")
        if max_tokens <= 0 or response_format not in ("text", "json_object"):
            raise ValueError("Invalid LLM_MAX_TOKENS or LLM_RESPONSE_FORMAT")
        if token_parameter not in ("max_tokens", "max_completion_tokens", ""):
            raise ValueError("Invalid LLM_TOKEN_PARAMETER")
        self.client = client
        self.async_client = async_client
        self.model = model
        self.timeout = timeout
        self.compact = compact
        self.options = {}
        if thinking not in ("auto", "true", "false"):
            raise ValueError("LLM_ENABLE_THINKING must be auto, true or false")
        if thinking != "auto":
            self.options["extra_body"] = {"enable_thinking": thinking == "true"}
        if temperature is not None:
            self.options["temperature"] = temperature
        if token_parameter:
            self.options[token_parameter] = max_tokens
        if response_format == "json_object":
            self.options["response_format"] = {"type": response_format}
        self._connection = {}
        if self.client is None and self.async_client is None:
            self._connection = {
                "base_url": os.getenv("LLM_BASE_URL", "").strip(),
                "api_key": os.getenv("LLM_API_KEY", "").strip(),
                "timeout": timeout,
                "max_retries": 0,
            }
            if not self._connection["base_url"] or not self._connection["api_key"]:
                raise ValueError("Set LLM_BASE_URL and LLM_API_KEY")
            self.client = OpenAI(**self._connection)

    @classmethod
    def from_env(cls):
        from ..ai_config import env_flag
        if not env_flag("LLM_ENABLED", True):
            raise ValueError("LLM_ENABLED is false")
        temperature = os.getenv("LLM_TEMPERATURE", "0.3").strip()
        try:
            temperature = float(temperature) if temperature else None
            max_tokens = int(os.getenv("LLM_MAX_TOKENS", "512"))
            timeout = float(os.getenv("LLM_TIMEOUT", "15"))
        except ValueError:
            raise ValueError("Check numeric LLM_TEMPERATURE, LLM_MAX_TOKENS and LLM_TIMEOUT settings") from None
        return cls(model=os.getenv("LLM_MODEL", "").strip(), temperature=temperature,
                   max_tokens=max_tokens, timeout=timeout,
                   thinking=os.getenv("LLM_ENABLE_THINKING", "auto").strip().lower(),
                   compact=env_flag("LLM_COMPACT_PROMPT_ENABLED"),
                   response_format=os.getenv("LLM_RESPONSE_FORMAT", "text").strip(),
                   token_parameter=os.getenv("LLM_TOKEN_PARAMETER", "max_tokens").strip())

    def _messages(self, text, capabilities, history, *, streaming=False):
        mark("llm_prompt_started")
        prompt = system_prompt(capabilities, streaming=streaming, history=bool(history), compact=self.compact)
        mark("llm_prompt_finished")
        return [
            {"role": "system", "content": prompt},
            *history,
            {"role": "user", "content": text},
        ]

    def decide(self, text, capabilities, *, history=()):
        messages = self._messages(text, capabilities, history)
        try:
            result = self.client.chat.completions.create(
                model=self.model, messages=messages, stream=False, **self.options)
        except APITimeoutError:
            raise LLMError("LLM request timed out") from None
        except APIConnectionError:
            raise LLMError("Could not connect to the LLM service") from None
        except APIStatusError as exc:
            details = {401: "check LLM_API_KEY", 403: "check model access",
                       429: "rate limit or quota reached", 400: "check model and request options"}
            reason = details.get(exc.status_code, "service rejected the request")
            raise LLMError(f"LLM HTTP {exc.status_code}: {reason}") from None
        except Exception:
            raise LLMError("LLM request failed") from None
        try:
            choice = result.choices[0]
            content = choice.message.content
        except (AttributeError, IndexError, TypeError):
            raise LLMError("LLM returned no completion") from None
        if getattr(choice, "finish_reason", None) not in (None, "stop") or getattr(choice.message, "refusal", None):
            raise LLMError("LLM completion was incomplete or refused")
        if not isinstance(content, str) or not content.strip():
            raise LLMError("LLM returned empty content")
        return content

    @asynccontextmanager
    async def streaming_session(self):
        if self.async_client is not None:
            yield
        else:
            async with AsyncOpenAI(**self._connection) as client:
                self.async_client = client
                try:
                    yield
                finally:
                    self.async_client = None

    async def stream(self, text, capabilities, *, history=()):
        options = {key: value for key, value in self.options.items() if key != "response_format"}
        messages = self._messages(text, capabilities, history, streaming=True)
        try:
            async with asyncio.timeout(self.timeout):
                # Standalone callers also get deterministic transport cleanup.
                async with (nullcontext(self.async_client) if self.async_client is not None
                            else AsyncOpenAI(**self._connection)) as client:
                    mark("llm_http_started")
                    stream = await client.chat.completions.create(
                        model=self.model, messages=messages, stream=True, **options)
                    mark("llm_http_headers")
                    async with stream:
                        finished = False
                        async for chunk in stream:
                            mark("llm_first_chunk")
                            usage = getattr(chunk, "usage", None)
                            tokens = getattr(usage, "prompt_tokens", None)
                            if isinstance(tokens, int) and (trace := current_trace.get()):
                                trace.increment("llm_prompt_tokens", tokens)
                            if not chunk.choices:
                                continue
                            choice = chunk.choices[0]
                            delta = choice.delta
                            if (finished or getattr(delta, "refusal", None)
                                    or getattr(delta, "tool_calls", None)
                                    or getattr(delta, "function_call", None)
                                    or choice.finish_reason not in (None, "stop")):
                                raise LLMError("LLM stream was incomplete or refused")
                            if getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None):
                                mark("llm_first_reasoning")
                            if delta.content:
                                mark("llm_first_content")
                                if not isinstance(delta.content, str):
                                    raise LLMError("LLM stream returned invalid content")
                                yield delta.content
                            finished = choice.finish_reason == "stop"
                        if not finished:
                            raise LLMError("LLM stream ended without a completion marker")
        except (TimeoutError, APITimeoutError):
            raise LLMError("LLM stream timed out") from None
        except APIConnectionError:
            raise LLMError("Could not connect to the LLM service") from None
        except APIStatusError as exc:
            raise LLMError(f"LLM stream HTTP {exc.status_code}") from None
