"""Randomize a newly parsed draft once, before any checker or blind solver sees it."""

import re
from random import SystemRandom

_LABELS = "ABCD"
_shuffle = SystemRandom().shuffle

# Do not try to rewrite arbitrary prose, equations, quotations or references.
_REFERENCE = re.compile(
    r"(?<!°)\b[A-D]\b|(?i:\b(?:opci[oó]n|respuesta|alternativa|inciso|letra|distractor|enunciado)"
    r"\s+(?:[a-d]|[1-4]|primera?|segunda?|tercera?|cuarta?|[úu]ltima|anterior|siguiente)\b"
    r"|\b(?:primer[ao]?|segund[ao]|tercer[ao]?|cuart[ao]|[úu]ltim[ao])\s+"
    r"(?:opci[oó]n|respuesta|alternativa|inciso|distractor|enunciado)\b"
    r"|\b(?:anteriores|de arriba|de abajo|las dos primeras|las dos [úu]ltimas)\b|\b[a-d][.)]\s)"
)


def randomize_options(fields: dict) -> dict:
    """Preserve invalid shapes for the checker. Never mutate the supplied draft."""
    options = fields.get("options")
    key = fields.get("answer_key")
    reasons = fields.get("distractor_rationales")
    if (not isinstance(options, list) or len(options) != 4
            or any(not isinstance(o, dict) or o.get("label") != label for o, label in zip(options, _LABELS))
            or not isinstance(key, str) or key not in set(_LABELS)
            or not isinstance(reasons, dict) or set(reasons) != set(_LABELS) - {key}):
        return fields
    if not isinstance(fields.get("stimulus"), dict):
        return fields
    prose = [fields.get("stem"), fields.get("explanation"), fields["stimulus"].get("text", ""),
             *(o.get("text") for o in options), *reasons.values()]
    if any(not isinstance(text, str) or _REFERENCE.search(text) for text in prose):
        return fields

    order = list(options)
    _shuffle(order)
    labels = {o["label"]: label for label, o in zip(_LABELS, order)}
    return {**fields, "options": [dict(o, label=labels[o["label"]]) for o in order],
            "answer_key": labels[key],
            "distractor_rationales": {labels[old]: reason for old, reason in reasons.items()}}
