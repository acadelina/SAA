"""Unit tests for the generation bookkeeping in scripts/llm/serve_local.py.

Needs neither torch, transformers nor fastapi: the module imports them only
inside create_app(), and these tests use a fake tokenizer and model that
work on plain lists of token ids.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "llm"))

import serve_local  # noqa: E402

EOS = 0


class _Ids:
    """Just enough of a 1-D tensor of token ids: slicing, shape and tolist()."""

    def __init__(self, ids: list[int]) -> None:
        self.ids = ids
        self.shape = (len(ids),)

    def __getitem__(self, index: slice) -> _Ids:
        return _Ids(self.ids[index])

    def tolist(self) -> list[int]:
        return list(self.ids)


class _FakeTokenizer:
    """Ids 1..n for a prompt of n words; id 100 + k for the k-th vocabulary word."""

    eos_token_id = EOS
    vocabulary = ["ready", "set", "go"]

    def apply_chat_template(
        self,
        messages: list[dict[str, Any]],
        add_generation_prompt: bool,
        return_dict: bool,
        return_tensors: str,
    ) -> dict[str, Any]:
        assert add_generation_prompt and return_dict and return_tensors == "pt"
        words = sum(len(m["content"].split()) for m in messages)
        # 3 extra ids stand in for the chat template's markers.
        return {"input_ids": _Ids(list(range(1, words + 4)))}

    def decode(self, ids: list[int], skip_special_tokens: bool) -> str:
        assert skip_special_tokens
        return " ".join(self.vocabulary[i - 100] for i in ids if i != EOS)


class _FakeModel:
    """Generates the given ids after the prompt, cut to max_new_tokens."""

    def __init__(self, generated: list[int]) -> None:
        self.generated = generated
        self.generation_config = SimpleNamespace(eos_token_id=EOS)

    def generate(self, input_ids: _Ids, max_new_tokens: int, **_: Any) -> list[_Ids]:
        return [_Ids(input_ids.ids + self.generated[:max_new_tokens])]


PROMPT = [{"role": "user", "content": "Reply with exactly one word: ready."}]


# Run in a fresh interpreter whose import system refuses the heavy libraries,
# so the test means the same thing whether or not they are installed and
# whatever other tests imported first.
_IMPORT_WITHOUT_HEAVY_LIBRARIES = """
import sys

BLOCKED = {"torch", "transformers", "fastapi", "uvicorn"}


class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError(f"blocked import of {name}")
        return None


sys.meta_path.insert(0, Block())
sys.path.insert(0, sys.argv[1])
import serve_local

serve_local.create_app
print("imported")
"""


def test_importing_the_module_needs_no_model_or_server_library() -> None:
    script_dir = Path(__file__).resolve().parents[1] / "scripts" / "llm"
    result = subprocess.run(
        [sys.executable, "-I", "-c", _IMPORT_WITHOUT_HEAVY_LIBRARIES, str(script_dir)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "imported"


def test_the_import_blocker_does_block() -> None:
    # Guards the test above: building the app must hit the blocker.
    script_dir = Path(__file__).resolve().parents[1] / "scripts" / "llm"
    code = _IMPORT_WITHOUT_HEAVY_LIBRARIES.replace(
        "serve_local.create_app\n", "serve_local.create_app()\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code, str(script_dir)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert "blocked import of fastapi" in result.stderr


def test_generate_reply_counts_the_ids_the_model_produced() -> None:
    reply, prompt_tokens, new_ids = serve_local.generate_reply(
        _FakeTokenizer(), _FakeModel([100, EOS]), PROMPT, max_new_tokens=64, temperature=0.0
    )
    assert reply == "ready"
    assert prompt_tokens == 9
    # The end-of-sequence id is generated and counted, though decoding drops it.
    assert new_ids == [100, EOS]


def test_generate_reply_stops_at_the_budget() -> None:
    _, _, new_ids = serve_local.generate_reply(
        _FakeTokenizer(), _FakeModel([100, 101, 102, EOS]), PROMPT, max_new_tokens=2, temperature=0
    )
    assert new_ids == [100, 101]


@pytest.mark.parametrize(
    ("configured", "expected"),
    [(EOS, {EOS}), ([EOS, 7], {EOS, 7}), (None, {EOS})],
)
def test_eos_ids_prefers_the_generation_config(configured: Any, expected: set[int]) -> None:
    model = SimpleNamespace(generation_config=SimpleNamespace(eos_token_id=configured))
    assert serve_local.eos_ids(model, _FakeTokenizer()) == expected


def test_finish_reason_is_stop_when_the_model_ends_itself() -> None:
    assert serve_local.finish_reason([100, EOS], {EOS}, max_new_tokens=64) == "stop"


def test_finish_reason_is_stop_when_eos_lands_exactly_on_the_budget() -> None:
    assert serve_local.finish_reason([100, EOS], {EOS}, max_new_tokens=2) == "stop"


def test_finish_reason_is_length_when_the_budget_runs_out() -> None:
    assert serve_local.finish_reason([100, 101], {EOS}, max_new_tokens=2) == "length"


def test_response_reports_real_usage_and_finish_reason() -> None:
    body = serve_local.completion_response("m", "ready", 9, 2, "stop")
    assert body["usage"] == {"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11}
    assert body["model"] == "m"
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"] == {"role": "assistant", "content": "ready"}
    assert body["choices"][0]["finish_reason"] == "stop"
