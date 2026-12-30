"""An answer must not be able to make the browser fetch an address without a click.

    python tests/test_auto_requests.py        (pytest also collects it)

Plain asserts, no Ollama, no browser. The model is replaced by a list of chunks, because the
interesting input is not WHAT the model says but where the chunk boundaries fall.
"""

import itertools
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from langchain_core.documents import Document
from langchain_core.messages import AIMessageChunk

import data.src.rag as rag
from data.src.guardrails.output_guardrails import (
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


def test_no_image_survives_any_chunk_size():
    for name, answer in IMAGES.items():
        for size, floor in itertools.product(range(1, len(answer) + 1), (1, 2, 20)):
            shown, handle = stream(cut(answer, size), floor)

            assert "![" not in shown, (name, size, floor, shown)
            assert "![" not in handle.response.answer, (name, size, floor)


def test_no_image_survives_random_chunks():
    pieces = ["!", "[", "]", "[9]", "[1]", " ", "\n", "x", "(u)", "![", "! ", "[12345"]
    rng = random.Random(0)

    for _ in range(4000):
        chunks = rng.choices(pieces, k=rng.randint(1, 12))
        shown, handle = stream(chunks, rng.choice((1, 2, 3)))

        assert "![" not in shown, chunks
        assert "![" not in (handle.response.answer or ""), chunks


def test_ordinary_answers_are_not_changed_or_lost():
    answer = "It works! [1] Really! See [the docs](x), a[0] != b[1], and stop!"

    for size, floor in itertools.product(range(1, 12), (1, 20)):
        shown, _ = stream(cut(answer, size), floor)
        assert shown == strip_unverified_citations(answer, SOURCES), (size, floor)


def test_blocking_path_and_summary():
    for name, answer in IMAGES.items():
        response = GenerationResponse(success=True, answer=answer, sources=SOURCES)

        assert validate_output(response) is None
        assert "![" not in response.answer, name
        assert "![" not in sanitize_summary(answer), name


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
