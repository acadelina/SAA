"""A free, local, CPU-only stand-in for the shared LLM in scripts/llm/check_vllm.py.

This is **not** the project's real serving stack. Section 4 of the Milestone
2 plan calls for vLLM serving a ~14B model (Qwen3-14B or Ministral 3 14B) on
a GPU; this project has none, so the real stack runs on a rented GPU pod (see
the "Local LLM (vLLM)" section of README.md). This script exists so
development that only needs *some* model answering through the same
OpenAI-compatible API can happen for free, on a laptop CPU, before anyone
pays for a GPU: trying prompts, exercising ``scripts/llm/check_vllm.py``, and
later, early tool-calling experiments.

It wraps a small instruct model from Hugging Face (default:
``Qwen/Qwen2.5-0.5B-Instruct``, about 1 GB, Apache-2.0, no login required) in
a minimal ``/v1/chat/completions`` endpoint, so client code never needs to
know whether it is talking to this or to real vLLM. Needs the ``local-llm``
extra: ``pip install -e ".[local-llm]"``. LOCAL_LLM_MODEL and LOCAL_LLM_PORT
override the model and the port (default 1235, next to LM Studio's 1234, so
both can run at once).

Usage:
    python -I scripts/llm/serve_local.py
    # then, in another terminal:
    VLLM_BASE_URL=http://127.0.0.1:1235/v1 VLLM_MODEL=Qwen/Qwen2.5-0.5B-Instruct \
        python -I scripts/llm/check_vllm.py
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastapi import FastAPI

DEFAULT_MODEL = os.environ.get("LOCAL_LLM_MODEL", "Qwen/Qwen2.5-0.5B-Instruct")
DEFAULT_PORT = int(os.environ.get("LOCAL_LLM_PORT", "1235"))


def count_tokens(tokenizer: Any, messages: list[dict[str, Any]], reply: str) -> tuple[int, int]:
    """Prompt and completion token counts, as the model's tokenizer sees them.

    The prompt is counted after the chat template is applied, which is what
    the model actually reads. return_dict=False keeps the result a plain list
    of ids on transformers versions that default to a dict.
    """
    prompt_ids = tokenizer.apply_chat_template(
        messages, add_generation_prompt=True, tokenize=True, return_dict=False
    )
    completion_ids = tokenizer.encode(reply, add_special_tokens=False)
    return len(prompt_ids), len(completion_ids)


def completion_response(
    model: str, reply: str, prompt_tokens: int, completion_tokens: int, max_new_tokens: int
) -> dict[str, Any]:
    """An OpenAI chat-completion body with real usage and finish_reason."""
    # Generation stops early at end-of-sequence; using the whole budget means
    # it was cut off, which clients such as check_vllm.py treat as a failure.
    finish_reason = "length" if completion_tokens >= max_new_tokens else "stop"
    return {
        "id": f"local-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": reply},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def create_app(model: str = DEFAULT_MODEL) -> FastAPI:
    """Build the app. The model loads when the server starts, not on import.

    fastapi and transformers are imported here too, so importing this module
    (for tests, or under ``uvicorn --reload``) needs neither.
    """
    from fastapi import FastAPI
    from transformers import pipeline

    state: dict[str, Any] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        state["generator"] = pipeline("text-generation", model=model, device="cpu")
        yield
        state.clear()

    app = FastAPI(lifespan=lifespan)

    @app.post("/v1/chat/completions")
    def chat_completions(body: dict[str, Any]) -> dict[str, Any]:
        """Just enough of the OpenAI chat-completions shape for the openai client."""
        generator = state["generator"]
        messages = body.get("messages", [])
        max_new_tokens = int(body.get("max_tokens") or 64)
        temperature = float(body.get("temperature") or 0.0)

        output = generator(
            messages,
            max_new_tokens=max_new_tokens,
            do_sample=temperature > 0,
            temperature=temperature if temperature > 0 else None,
            pad_token_id=generator.tokenizer.eos_token_id,
        )
        reply = output[0]["generated_text"][-1]["content"]

        prompt_tokens, completion_tokens = count_tokens(generator.tokenizer, messages, reply)
        return completion_response(model, reply, prompt_tokens, completion_tokens, max_new_tokens)

    return app


def main() -> None:
    import uvicorn

    uvicorn.run(create_app(), host="127.0.0.1", port=DEFAULT_PORT, log_level="info")


if __name__ == "__main__":
    main()
