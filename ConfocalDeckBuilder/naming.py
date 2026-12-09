"""Configurable channel naming: turn an image filename into per-channel names."""
import re
from dataclasses import asdict, dataclass, field

STOP = re.compile(r"\d+(XL?)?")  # magnification (40X, 20XL) or frame number (001)


@dataclass
class Slot:
    mode: str = "word"  # "word" takes a filename word; "fixed" uses a typed label
    word: int = 1  # 1-based word index, counted from the start word (or first word when blank)
    label: str = ""  # used when mode is "fixed"


def _default_slots():
    return [Slot("word", i) for i in range(1, 5)]


@dataclass
class NamingConfig:
    start_word: str = "DAPI"
    slots: list = field(default_factory=_default_slots)

    def to_dict(self):
        return {"start_word": self.start_word, "slots": [asdict(s) for s in self.slots]}

    @classmethod
    def from_dict(cls, d):
        slots = [Slot(s.get("mode", "word"), int(s.get("word", 1)), s.get("label", ""))
                 for s in d.get("slots", [])]
        return cls(start_word=d.get("start_word", "DAPI"), slots=slots or _default_slots())


def _split(base, start):
    """Return (prefix, words) for a base name under the start-word rule."""
    toks = base.split("_")
    if start == "":
        prefix, rest = (toks[0] if toks else ""), toks[1:]
    elif start in toks:
        i = toks.index(start)
        prefix, rest = "_".join(toks[:i]), toks[i:]
    else:
        return base, []
    words = []
    for t in rest:
        if STOP.fullmatch(t):
            break
        words.append(t)
    return prefix, words


def _resolve_slot(k, slot, words, start):
    if slot.mode == "fixed":
        if slot.label.strip():
            return slot.label.strip(), None
        return None, f"C{k} has no name: empty fixed label"
    if not words and start:
        return None, f"C{k} has no name: '{start}' not found in filename"
    if not 1 <= slot.word <= len(words):
        avail = len(words) - 1 if start else len(words)
        where = f" after '{start}'" if start else ""
        noun = "word" if avail == 1 else "words"
        return None, f"C{k} has no name: filename has only {avail} {noun}{where}"
    return words[slot.word - 1], None


def resolve_names(base, cfg, n):
    """Names for the first n slots, or (None, reason) when any slot cannot be named.

    Returns (names or None, sample prefix, reason when names is None).
    """
    prefix, words = _split(base, cfg.start_word)
    names = []
    for k in range(1, n + 1):
        if k > len(cfg.slots):
            return None, prefix, f"C{k} has no name: no slot configured"
        name, why = _resolve_slot(k, cfg.slots[k - 1], words, cfg.start_word)
        if why:
            return None, prefix, why
        names.append(name)
    return _unique(names), prefix, ""


def _unique(names):
    """Settings are kept by name: a repeated name (or a fluorescence channel called "TL") gets " (C<k>)" added."""
    seen, out = {"TL"}, []
    for k, name in enumerate(names, 1):
        if name in seen:
            name = f"{name} (C{k})"
        seen.add(name)
        out.append(name)
    return out
