# SPDX-License-Identifier: GPL-2.0-only
"""Your own names for inputs, outputs, playback channels and mixes ("Vocal mic", "Stage").

They are kept on this computer, in labels.json in the data folder, and only
change what `show` and the other listings print; the Scarlett is not told.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import model, paths

FILE_NAME = "labels.json"
MAX_LENGTH = 40


class LabelError(Exception):
    """What was typed cannot be used as a name; the message says why."""


def nameable() -> list[str]:
    """Every name a label can be attached to, as this tool prints it."""
    found = [model.source_name(s) for s in model.all_source_ids() if s != model.PORT_NONE]
    found += [n for n in map(model.dest_name, model.all_dest_ids()) if not n.startswith(("Mixer Input", "DSP Input"))]
    found += list(model.STEREO_MIX_NAMES)
    return sorted(set(found) - {"Off"}, key=lambda n: (re.sub(r"\d+", "", n), int(re.sub(r"\D", "", n) or 0)))


def canonical(text: str) -> str:
    """'output 3', 'input 1', 'mix b', 'PLAYBACK 2' -> the name as printed."""
    norm = re.sub(r"\s+", " ", text.strip().lower())
    norm = re.sub(r"^(input|in) (\d)$", r"analogue \2", norm)
    norm = re.sub(r"^analog ", "analogue ", norm)
    norm = re.sub(r"^mix ([a-z])$", r"mix \1", norm)
    norm = re.sub(r"^([a-z]+)(\d)$", r"\1 \2", norm)
    for name in nameable():
        if name.lower() == norm:
            return name
    raise LabelError(f"{text!r} is not something that can be named. These can: {', '.join(nameable())}")


def path() -> Path:
    return paths.data_dir() / FILE_NAME


def load() -> dict[str, str]:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    known = set(nameable())
    return {k: v for k, v in data.items() if k in known and isinstance(v, str) and v.strip()}


def save(labels: dict[str, str]) -> Path:
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(sorted(labels.items())), indent=2) + "\n", encoding="utf-8")
    tmp.replace(target)
    return target


def set_label(labels: dict[str, str], what: str, text: str | None) -> tuple[str, dict[str, str]]:
    """Return (canonical name, new labels) with `what` named `text`, or unnamed when text is None or empty."""
    key = canonical(what)
    new = dict(labels)
    text = (text or "").strip()
    if not text:
        new.pop(key, None)
        return key, new
    if len(text) > MAX_LENGTH or any(ord(ch) < 32 for ch in text):
        raise LabelError(f"a name is up to {MAX_LENGTH} characters, on one line")
    new[key] = text
    return key, new


def tag(name: str, labels: dict[str, str] | None) -> str:
    """'Output 3' -> 'Output 3 "Stage left"' when it has a name."""
    if labels and name in labels:
        return f'{name} "{labels[name]}"'
    return name


def tag_mix_source(name: str, labels: dict[str, str] | None) -> str:
    """'Mix A L' takes the name given to 'Mix A'."""
    if labels and name not in labels:
        match = re.fullmatch(r"(Mix [A-Z]) ([LR])", name)
        if match and match.group(1) in labels:
            return f'{name} "{labels[match.group(1)]}"'
    return tag(name, labels)
