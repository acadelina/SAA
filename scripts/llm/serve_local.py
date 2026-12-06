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
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from transformers import pipeline

DEFAULT_MODEL = os.environ.get("LOCAL_LLM_MODEL", "Qwen/Qwen2.5-0.5B-Instruct")
DEFAULT_PORT = int(os.environ.get("LOCAL_LLM_PORT", "1235"))

app = FastAPI()
_generator = pipeline("text-generation", model=DEFAULT_MODEL, device="cpu")


@app.post("/v1/chat/completions")
def chat_completions(body: dict[str, Any]) -> JSONResponse:
    """Just enough of the OpenAI chat-completions shape for check_vllm.py and the openai client."""
    messages = body.get("messages", [])
    max_new_tokens = int(body.get("max_tokens") or 64)
    temperature = float(body.get("temperature") or 0.0)

    output = _generator(
        messages,
        max_new_tokens=max_new_tokens,
        do_sample=temperature > 0,
        temperature=temperature if temperature > 0 else None,
        pad_token_id=_generator.tokenizer.eos_token_id,
    )
    reply = output[0]["generated_text"][-1]["content"]

    return JSONResponse(
        {
            "id": f"local-{uuid.uuid4().hex[:12]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": DEFAULT_MODEL,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": reply},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }
    )


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=DEFAULT_PORT, log_level="info")


if __name__ == "__main__":
    main()
