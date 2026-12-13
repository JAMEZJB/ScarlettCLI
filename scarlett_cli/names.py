# SPDX-License-Identifier: GPL-2.0-only
"""Turn what a person types into the device's inputs, mixes and routing points.

Names are forgiving: case and spacing do not matter, "pb" stands for
Playback, "an" for Analogue, and a pair can be written "1-2", "1/2" or
"1+2". Each parser raises UnknownName with the choices when it cannot tell
what was meant.
"""

from __future__ import annotations

import re

from . import model


class UnknownName(ValueError):
    """What was typed is not a name this tool knows; the message lists the choices."""


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def _split_word_and_rest(text: str) -> tuple[str, str]:
    match = re.match(r"^([a-z ]*[a-z])?\s*(.*)$", _norm(text))
    word, rest = (match.group(1) or "").strip(), (match.group(2) or "").strip()
    # "headphone l": the side is not part of the word.
    side = re.fullmatch(r"(.*\S) (l|r|left|right)", word)
    if side:
        word, rest = side.group(1), f"{side.group(2)} {rest}".strip()
    return word, rest


def _numbers(rest: str, highest: int, what: str) -> list[int]:
    """'3' -> [3]; '1-2' -> [1, 2]. Pairs must be 1-2, 3-4 or 5-6."""
    match = re.fullmatch(r"(\d+)(?:\s*[-/+&]\s*(\d+))?", rest)
    if not match:
        raise UnknownName(f"{what}: expected a number or a pair such as 1-2, found {rest!r}")
    first = int(match.group(1))
    numbers = [first]
    if match.group(2) is not None:
        second = int(match.group(2))
        if first % 2 != 1 or second != first + 1:
            raise UnknownName(f"{what}: {rest!r} is not a pair (pairs are 1-2, 3-4, 5-6)")
        numbers.append(second)
    if any(not 1 <= n <= highest for n in numbers):
        raise UnknownName(f"{what}: there are only {highest}")
    return numbers


_ANALOGUE_WORDS = ("analogue", "analog", "an", "a", "input", "in")
_PLAYBACK_WORDS = ("playback", "pb", "p", "daw", "usb")
_OFF_WORDS = ("off", "none", "nothing", "silence")


def parse_mix(text: str) -> int:
    """'A', 'mix b' -> index of the stereo mix (0 to 2)."""
    match = re.fullmatch(r"(?:mix ?)?([a-z])", _norm(text))
    letters = [name[-1].lower() for name in model.STEREO_MIX_NAMES]
    if not match or match.group(1) not in letters:
        raise UnknownName(f"{text!r} is not a mix; the mixes are {', '.join(model.STEREO_MIX_NAMES)}")
    return letters.index(match.group(1))


def parse_channels(text: str) -> list[int]:
    """'playback 1', 'pb1-2', 'analogue 3' -> mixer channel indexes (0 to 9)."""
    word, rest = _split_word_and_rest(text)
    if word in _ANALOGUE_WORDS:
        return [n - 1 for n in _numbers(rest, model.ANALOGUE_INPUTS, "Analogue")]
    if word in _PLAYBACK_WORDS:
        return [model.ANALOGUE_INPUTS + n - 1 for n in _numbers(rest, model.PCM_SOURCES, "Playback")]
    raise UnknownName(
        f"{text!r} is not a mixer channel; the channels are Analogue 1 to {model.ANALOGUE_INPUTS} "
        f"and Playback 1 to {model.PCM_SOURCES} (a pair is written like 'playback 1-2')"
    )


def parse_pair(text: str) -> int:
    """'playback 1-2' (or either channel of it) -> index of the stereo pair (0 to 4)."""
    return parse_channels(text)[0] // 2


def parse_input(text: str) -> int:
    """'1', 'input 2', 'analogue 3' -> input number (1 to 4)."""
    word, rest = _split_word_and_rest(text)
    if word not in ("",) + _ANALOGUE_WORDS or not rest.isdigit() or not 1 <= int(rest) <= model.ANALOGUE_INPUTS:
        raise UnknownName(f"{text!r} is not an input; the inputs are 1 to {model.ANALOGUE_INPUTS}")
    return int(rest)


def _sides(rest: str, what: str) -> list[int]:
    """'' -> [0, 1]; 'l'/'1' -> [0]; 'r'/'2' -> [1]; '1-2' -> [0, 1]."""
    table = {"": [0, 1], "l": [0], "left": [0], "1": [0], "r": [1], "right": [1], "2": [1]}
    key = re.sub(r"\s*([-/+&])\s*", r"\1", rest).replace("/", "-").replace("&", "-")
    if key == "1-2":
        return [0, 1]
    if key not in table:
        raise UnknownName(f"{what}: expected L, R or nothing, found {rest!r}")
    return table[key]


def parse_destinations(text: str) -> list[int]:
    """'output 1', 'outputs 3-4', 'headphones', 'loopback', 'record 2' -> destination IDs."""
    word, rest = _split_word_and_rest(text)
    word = word[:-1] if word.endswith("s") and word not in ("headphones", "phones") else word
    if word in ("output", "out", "line out", "monitor"):
        return [model.PORT_ANALOGUE + n - 1 for n in _numbers(rest, 4, "Output")]
    if word in ("headphone", "headphones", "phones", "hp"):
        return [model.PORT_ANALOGUE + 4 + side for side in _sides(rest, "Headphones")]
    if word in ("record", "rec", "capture"):
        return [model.PORT_PCM + n - 1 for n in _numbers(rest, 4, "Record")]
    if word in ("loopback", "loop"):
        return [model.PORT_PCM + 4 + side for side in _sides(rest, "Loopback")]
    if word in ("mixer input", "dsp input"):
        raise UnknownName(f"{text!r} is fixed inside the Scarlett; this tool does not re-route it")
    raise UnknownName(
        f"{text!r} is not somewhere audio can be sent; the choices are Output 1 to 4, Headphones (L or R), "
        "Record 1 to 4 and Loopback (1 or 2). A pair is written like 'output 1-2'"
    )


def parse_sources(text: str) -> list[int]:
    """'mix a', 'mix b l', 'analogue 1-2', 'playback 3', 'dsp', 'off' -> source IDs."""
    word, rest = _split_word_and_rest(text)
    if word in _OFF_WORDS and not rest:
        return [model.PORT_NONE]
    if word in _ANALOGUE_WORDS:
        return [model.PORT_ANALOGUE + n - 1 for n in _numbers(rest, model.ANALOGUE_INPUTS, "Analogue")]
    if word in _PLAYBACK_WORDS:
        return [model.PORT_PCM + n - 1 for n in _numbers(rest, model.PCM_SOURCES, "Playback")]
    if word == "dsp":
        sides = _sides(rest, "DSP")
        return [model.PORT_MIX + model.NUM_MIXES + side for side in sides]
    match = re.fullmatch(r"mix ?([a-z])(?: ?(l|r|left|right))?", _norm(text))
    if match:
        mix = parse_mix(match.group(1))
        sides = _sides(match.group(2) or "", "Mix")
        return [model.PORT_MIX + 2 * mix + side for side in sides]
    raise UnknownName(
        f"{text!r} is not a source; the choices are Analogue 1 to 4, Playback 1 to 6, "
        "Mix A, B or C (optionally L or R), DSP 1 or 2, and Off"
    )


def parse_on_off(text: str, what: str) -> bool:
    value = _norm(text)
    if value in ("on", "yes", "true", "1"):
        return True
    if value in ("off", "no", "false", "0"):
        return False
    raise UnknownName(f"{what}: expected on or off, found {text!r}")
