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


def generate_reply(
    tokenizer: Any,
    model: Any,
    messages: list[dict[str, Any]],
    max_new_tokens: int,
    temperature: float,
) -> tuple[str, int, list[int]]:
    """Generate one reply: its text, the prompt length and the generated token ids.

    Both counts come from the token ids the model actually read and produced,
    not from re-encoding the decoded text, which can differ (special tokens
    are dropped when decoding, and a re-encoding need not match the ids
    generated).
    """
    inputs = tokenizer.apply_chat_template(
        messages, add_generation_prompt=True, return_dict=True, return_tensors="pt"
    )
    prompt_tokens = int(inputs["input_ids"].shape[-1])
    output = model.generate(
        **inputs,
        max_new_tokens=max_new_tokens,
        do_sample=temperature > 0,
        temperature=temperature if temperature > 0 else None,
        pad_token_id=tokenizer.eos_token_id,
    )
    new_ids = [int(i) for i in output[0][prompt_tokens:].tolist()]
    reply = tokenizer.decode(new_ids, skip_special_tokens=True)
    return reply, prompt_tokens, new_ids


def eos_ids(model: Any, tokenizer: Any) -> set[int]:
    """The ids that end generation: the model's generation config, else the tokenizer's."""
    configured = getattr(getattr(model, "generation_config", None), "eos_token_id", None)
    if configured is None:
        configured = tokenizer.eos_token_id
    if configured is None:
        return set()
    if isinstance(configured, int):
        return {configured}
    return {int(i) for i in configured}


def finish_reason(new_ids: list[int], stop_ids: set[int], max_new_tokens: int) -> str:
    """stop if the model ended on its own, length if it ran out of budget."""
    if new_ids and new_ids[-1] in stop_ids:
        return "stop"
    return "length" if len(new_ids) >= max_new_tokens else "stop"


def completion_response(
    model: str, reply: str, prompt_tokens: int, completion_tokens: int, finish: str
) -> dict[str, Any]:
    """An OpenAI chat-completion body with real usage and finish_reason."""
    return {
        "id": f"local-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": reply},
                "finish_reason": finish,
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
    from transformers import AutoModelForCausalLM, AutoTokenizer

    state: dict[str, Any] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        state["tokenizer"] = AutoTokenizer.from_pretrained(model)
        state["model"] = AutoModelForCausalLM.from_pretrained(model)  # CPU by default
        yield
        state.clear()

    app = FastAPI(lifespan=lifespan)

    @app.post("/v1/chat/completions")
    def chat_completions(body: dict[str, Any]) -> dict[str, Any]:
        """Just enough of the OpenAI chat-completions shape for the openai client."""
        tokenizer, llm = state["tokenizer"], state["model"]
        messages = body.get("messages", [])
        max_new_tokens = int(body.get("max_tokens") or 64)
        temperature = float(body.get("temperature") or 0.0)

        reply, prompt_tokens, new_ids = generate_reply(
            tokenizer, llm, messages, max_new_tokens, temperature
        )
        finish = finish_reason(new_ids, eos_ids(llm, tokenizer), max_new_tokens)
        return completion_response(model, reply, prompt_tokens, len(new_ids), finish)

    return app


def main() -> None:
    import uvicorn

    uvicorn.run(create_app(), host="127.0.0.1", port=DEFAULT_PORT, log_level="info")


if __name__ == "__main__":
    main()
