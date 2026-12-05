"""What a full section is. The skeleton is the floor, not the draft."""

from __future__ import annotations

from typing import Any, Dict

# min/max are sentence counts. A section is full only when the model wrote it
# inside this range and every sentence passed.
TARGETS: Dict[str, Dict[str, Any]] = {
    "opening": {"min": 3, "max": 4, "label": "This morning"},
    "setup": {"min": 5, "max": 7, "label": "Session setup", "paragraphs": 2},
    "mover": {"min": 1, "max": 2, "label": "Mover card"},
    "levels": {"min": 2, "max": 2, "label": "The line that matters"},
    "watch": {"min": 3, "max": 4, "label": "Today's watch"},
    "risk": {"min": 2, "max": 3, "label": "Biggest risk"},
    "scenarios": {"min": 2, "max": 3, "label": "Scenarios"},
}

CODE_WORDS = {
    "unknown_ticker": "a name in the sentence is not this section's ticker or company",
    "window_mismatch": "the sentence uses a time word from the other window",
    "ungrounded_cause": "the sentence gives a cause the facts do not contain",
    "literal_number": "the sentence contains a digit; use a placeholder",
    "bare_placeholder": "a fact key is written without braces; write it as {{KEY}}",
    "ticker_case": "an index ticker is not in capitals; write $SPY, $QQQ, $IWM",
    "long_sentence": "the sentence is over 35 words; shorten it",
    "banned_phrase": "the sentence uses a banned phrase",
    "unsupported_claim": "the fact check found a claim the facts do not support",
    "below_target": "the section has fewer sentences than its minimum",
    "above_target": "the section has more sentences than its maximum",
    "empty": "the model returned nothing usable",
}
