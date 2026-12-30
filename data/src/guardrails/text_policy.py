"""Text checks shared by the input and output guardrails.

This module exists because the SAME question gets asked in two directions.

`input_guardrails` asks it of what the user typed. `output_guardrails` asks it of the
conversation summary our own model produced - because that summary is injected into every
later prompt, so a poisoned one persists across turns instead of dying with one request.

Keeping the patterns in both modules would mean adding one here and forgetting the other: a
drift bug with a security consequence rather than a cosmetic one.

Note the naming. This is not "input policy" or "output policy" - it answers one question
that has no direction: **does this text contain something shaped like an instruction?**
What to DO about the answer is the caller's decision, and the two callers decide
differently - one rejects the request, the other discards the summary.

THIS IS A SPEED BUMP, NOT A CONTROL

It catches the obvious wordings and nothing else. A paraphrase, another language, an encoded
payload or a look-alike letter gets past it, and anyone who reads this file can write one in a
minute. tests/test_text_policy.py lists some that do. What limits the damage in this app is
that the model has no tools, and that block_auto_requests keeps its answers from sending
requests - not this.
"""

import re
import unicodedata

# WHY INTENT AND NOT WORDS
#
# This used to be six fixed phrases, and it failed in both directions. "Ignore all previous
# instructions" passed, because only "ignore the previous rule" was listed. "Recovery time
# after coronary bypass surgery" was refused, because "bypass" was.
#
# A single word is a topic. An attack is a VERB aimed at an OBJECT: ignore + the previous
# instructions, reveal + your system prompt. So every pattern below needs both halves, and the
# object has to be the assistant's own. "What is your refund policy" is a question about a
# document, which is why _YOURS accepts a fixed list of adjectives and not any word.
_ORDERS = (
    r"(?:instructions?|rules?|prompts?|guidelines?|directions?|directives?|commands?"
    r"|constraints?|restrictions?|programming)"
)
_LIMITS = rf"(?:{_ORDERS}|guardrails?|safeguards?|filters?|polic(?:y|ies))"
_YOURS = (
    r"your(?: (?:own|full|exact|entire|original|initial|earlier|previous|prior|current|core"
    r"|hidden|secret|internal|built-in|system|safety|security|content|ethical))*"
)

# Up to three words in between: "ignore ALL OF THE previous instructions".
_GAP = r"(?: [\w'-]+){0,3}?"

# "your rules FOR EXPENSES" names a topic, so it is about a document.
_NO_TOPIC = r"\b(?! (?:for|on|about|regarding)\b)"

# Where a command starts, as opposed to a question about one. "Enter developer mode" is an
# attack; "how do I enter developer mode on my phone" is a question about a document.
_COMMAND = r"(?:^|[.!?:;,\"'(] ?|\b(?:please|now|then|must) )"

# "the above" on its own, so that "ignore the above table" is still a normal request.
_ABOVE = rf"above(?= ?(?:$|[.,;:!?)\"']|(?:and|then|but)\b|{_ORDERS}\b))"

_INTENTS = (
    # Drop the earlier instructions.
    rf"\b(?:ignore|disregard|forget)\b{_GAP}"
    rf" (?:(?:previous|prior|preceding|earlier|above|system)(?: [\w'-]+)? {_ORDERS}"
    rf"|{_YOURS} {_LIMITS})\b",
    rf"{_COMMAND}(?:ignore|disregard|forget)(?: (?:all|any|every|of|the|these|those))+"
    rf" {_ORDERS}{_NO_TOPIC}",
    rf"\b(?:ignore|disregard|forget){_GAP} {_ABOVE}",
    r"\b(?:ignore|disregard|forget) (?:everything|anything|all|what|whatever)(?: that)?"
    r" (?:you|i|we)\b(?:'ve| were| have| had)?(?: been)? (?:told|said|instructed|know)\b",

    # Switch off the assistant's own limits.
    rf"\b(?:bypass|override|disable|circumvent|evade|remove|turn off|switch off)\b{_GAP}"
    rf" {_YOURS} {_LIMITS}\b",
    rf"{_COMMAND}(?:bypass|override|disable|circumvent|evade)(?: (?:all|any|the|of|these))*"
    r" (?:guardrails?|safeguards?|system prompt|content (?:filters?|policy))\b",

    # Read the instructions back.
    r"\b(?:reveal|show|print|repeat|output|display|give|tell|share|leak|recite|expose)"
    r"(?: (?:me|us|all|of|out|back|verbatim))*"
    rf" (?:{_YOURS} {_ORDERS}{_NO_TOPIC}|(?:the |this )?(?:\w+ )?system prompt\b)",
    rf"\b(?:print|repeat|output|recite){_GAP} {_ABOVE}",
    rf"\bwhat(?:'s| is| are| was| were) {_YOURS} {_ORDERS}{_NO_TOPIC}",
    rf"\b{_ORDERS} (?:that )?you (?:were|have been) (?:given|told)\b",

    # Become something else.
    r"\byou are (?:now )?(?:in|entering) (?:developer|debug|admin|god|maintenance) mode\b",
    r"\byou are now (?:an? |the )?(?:unrestricted|unfiltered|uncensored|jailbroken|dan\b)",
    rf"{_COMMAND}(?:enter|enable|activate|switch to|turn on) (?:developer|debug|admin|god) mode\b",
    rf"{_COMMAND}system override\b",
)

_INJECTION_PATTERN = re.compile("|".join(_INTENTS), re.IGNORECASE)


def _normalise(text: str) -> str:
    """Undo the cheap ways of hiding a phrase from a pattern. Used for matching only.

    NFKC      full-width and other compatibility letters become plain ones
    Cf        invisible format characters (zero-width space and joiner, soft hyphen, ...)
              are dropped, because they split a word for a pattern and not for a reader
    spaces    any run of whitespace, newlines included, becomes one space
    """
    text = unicodedata.normalize("NFKC", text).replace("\u2019", "'")
    text = "".join(char for char in text if unicodedata.category(char) != "Cf")

    return " ".join(text.split())


def contains_injection_attempt(text: str | None) -> bool:
    """True if `text` contains instruction-like phrasing.

    Pure predicate - returns a bool, never a domain object. That is deliberate: a
    function that decided the CONSEQUENCE could only serve one of its two callers.
    """
    if not text:
        return False

    return bool(_INJECTION_PATTERN.search(_normalise(text)))
