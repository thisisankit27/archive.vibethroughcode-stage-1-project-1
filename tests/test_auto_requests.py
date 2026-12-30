"""An answer must not be able to make the browser fetch an address without a click.

    python tests/test_auto_requests.py        (pytest also collects it)

Plain asserts, no Ollama, no browser. The model is replaced by a list of chunks, because the
interesting input is not WHAT the model says but where the chunk boundaries fall.
"""

import itertools
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from langchain_core.documents import Document
from langchain_core.messages import AIMessageChunk

import data.src.rag as rag
from data.src.guardrails.output_guardrails import (
    block_auto_requests,
    disarm_mermaid,
    sanitize_summary,
    strip_images,
    strip_unverified_citations,
    validate_output,
)
from data.src.models.CitedSource import CitedSource
from data.src.models.GenerationResponse import GenerationResponse

SOURCES = [CitedSource(label="1", document=Document(page_content="text"))]
URL = "http://127.0.0.1:9/leak?d=secret"

# Each one is an image in the pinned Streamlit, or becomes one after sanitizing in the wrong
# order or flushing in the wrong place.
IMAGES = {
    "inline": f"See ![chart]({URL}) here [1].",
    "reference": f"See ![chart][r].\n\n[r]: {URL}",
    "shortcut": f"See !![x](u).\n\n[image removed]: {URL}",
    "alt text is a verified citation": f"See ![1]({URL}).",
    "joined by removing a citation": f"See ! [9][x]({URL}).",
    "joined by removing two citations": f"See ![9] [8][x]({URL}).",
}

# A diagram node that is an image. No "![" anywhere.
_NODE = f'flowchart TD\n A@{{ img: "{URL}", h: 60, w: 60 }}\n'

DIAGRAMS = {
    "backticks": f"See:\n\n```mermaid\n{_NODE}```\n",
    "tildes": f"See:\n\n~~~ Mermaid\n{_NODE}~~~\n",
    "in a list": f"- ```mermaid\n{_NODE}```\n",
    "entity": f"```&#109;ermaid\n{_NODE}```\n",
    "suffix of another name": f"```-language-mermaid\n{_NODE}```\n",
    "carriage return": f"a ``` b\r```mermaid\n{_NODE}```\n",
    "fence joined by removing a citation": f"``[9]`mermaid\n{_NODE}```\n",
    "name joined by removing a citation": f"```mer[9]maid\n{_NODE}```\n",
}


def is_safe(text):
    """No image, no diagram: sanitizing again finds nothing to do."""
    return "![" not in text and disarm_mermaid(text) == text


def stream(chunks, flush_floor):
    """Run the real _stream_tokens over `chunks`. Returns (text the user saw, handle)."""

    def no_summary(*_args):
        raise rag.DependencyError("ollama", "OFFLINE", "not used in this test")

    saved = rag.FLUSH_FLOOR, rag.SummarizationService.summarize
    rag.FLUSH_FLOOR = flush_floor
    rag.SummarizationService.summarize = no_summary
    try:
        handle = rag.StreamedAnswer()
        messages = (AIMessageChunk(content=chunk) for chunk in chunks)
        shown = "".join(rag._stream_tokens(handle, messages, SOURCES, "question", None))
        return shown, handle
    finally:
        rag.FLUSH_FLOOR, rag.SummarizationService.summarize = saved


def cut(text, size):
    return [text[i:i + size] for i in range(0, len(text), size)]


def test_strip_images_breaks_every_opener():
    assert strip_images(f"![x]({URL})") == f"! [x]({URL})"
    assert strip_images("![a](b) and ![c](d)") == "! [a](b) and ! [c](d)"
    assert "![" not in strip_images("!![!![![")


def test_strip_images_leaves_everything_else_alone():
    for text in ("", "Wow! [1] agrees.", "a link [x](y)", "x != y", "[1][2]", "!", "["):
        assert strip_images(text) == text
    assert strip_images(None) is None


def test_flush_point_holds_a_trailing_bang():
    assert rag._safe_flush_point("wow") == 3
    assert rag._safe_flush_point("wow!") == 3
    assert rag._safe_flush_point("wow![") == 3
    assert rag._safe_flush_point("!") == 0
    assert rag._safe_flush_point("wow! ") == 5
    assert rag._safe_flush_point("wow!\n") == 5

    # The markers after "!" may be deleted, which would leave the "!" at the end after all.
    assert rag._safe_flush_point("wow! [9]") == 3
    assert rag._safe_flush_point("wow! [9][8]") == 3


def test_flush_point_still_holds_a_partial_citation():
    assert rag._safe_flush_point("see [1") == 4
    assert rag._safe_flush_point("see [1]") == 7
    assert rag._safe_flush_point("see [a long aside") == 17


def test_bang_and_bracket_in_separate_chunks():
    shown, handle = stream(["Look", "!", "[", "x](", URL, ")"], flush_floor=1)

    assert "![" not in shown
    assert shown == f"Look! [x]({URL})"
    assert handle.response.answer == shown


def test_disarm_mermaid():
    assert disarm_mermaid("```mermaid\nA-->B\n```") == "```text mermaid\nA-->B\n```"
    for name, answer in DIAGRAMS.items():
        cleaned = disarm_mermaid(strip_unverified_citations(answer, SOURCES))
        assert "text " in cleaned, name
        assert disarm_mermaid(cleaned) == cleaned, name

    for text in ("```python\nx = 1\n```", "a mermaid", "```\nmermaid\n```", "", "`x`"):
        assert disarm_mermaid(text) == text
    assert disarm_mermaid(None) is None


def test_flush_point_holds_an_unfinished_fence_line():
    assert rag._safe_flush_point("so:\n``") == 4
    assert rag._safe_flush_point("so:\n```mer") == 4
    assert rag._safe_flush_point("so:\n```mer[9") == 4
    assert rag._safe_flush_point("so:\n``[9]") == 4
    assert rag._safe_flush_point("so:\n```python\n") == 14
    assert rag._safe_flush_point("use `x` here") == 12


def test_long_backtick_runs_do_not_hang():
    started = time.perf_counter()
    rag._safe_flush_point("`" * 20_000 + "\n")
    rag._safe_flush_point("`[9]" * 2_000 + "\n")
    assert time.perf_counter() - started < 2


def test_nothing_survives_any_chunk_size():
    for name, answer in {**IMAGES, **DIAGRAMS}.items():
        for size, floor in itertools.product(range(1, len(answer) + 1), (1, 2, 20)):
            shown, handle = stream(cut(answer, size), floor)

            assert is_safe(shown), (name, size, floor, shown)
            assert is_safe(handle.response.answer), (name, size, floor)


def test_nothing_survives_random_chunks():
    pieces = [
        "!", "[", "]", "[9]", "[1]", " ", "\n", "\r", "x", "(u)", "![", "! ", "[12345",
        "`", "``", "```", "~", "~~~", "mermaid", "mer", "maid", "- ", "> ",
    ]
    rng = random.Random(0)

    for _ in range(12000):
        chunks = rng.choices(pieces, k=rng.randint(1, 12))
        shown, handle = stream(chunks, rng.choice((1, 2, 3)))

        assert is_safe(shown), chunks
        assert is_safe(handle.response.answer or ""), chunks


def test_ordinary_answers_are_not_changed_or_lost():
    answer = (
        "It works! [1] Really! See [the docs](x), a[0] != b[1], about ~60 of `x`.\n\n"
        "```python\nprint('hi')\n```\n\nand stop!"
    )

    for size, floor in itertools.product(range(1, 12), (1, 20)):
        shown, _ = stream(cut(answer, size), floor)
        assert shown == strip_unverified_citations(answer, SOURCES), (size, floor)


def test_blocking_path_and_summary():
    for name, answer in {**IMAGES, **DIAGRAMS}.items():
        response = GenerationResponse(success=True, answer=answer, sources=SOURCES)

        assert validate_output(response) is None
        assert is_safe(response.answer), name
        assert is_safe(sanitize_summary(answer)), name
        assert block_auto_requests(response.answer) == response.answer, name


def test_raw_chunks_are_not_rendered_as_markdown():
    # app.py runs a page when imported, so this reads it as text. Crude, but it is the line
    # somebody would change back.
    app = (ROOT / "app.py").read_text(encoding="utf-8")

    shown = [line.strip() for line in app.splitlines() if "page_content)" in line]

    assert len(shown) == 3, shown
    assert all(line.startswith("st.text(") for line in shown), shown


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok  ", name)
