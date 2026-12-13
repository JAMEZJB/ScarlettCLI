# SPDX-License-Identifier: GPL-2.0-only
"""Command line for Scarlett CLI."""

from __future__ import annotations

import argparse
import datetime
import io
import json
import sys
import time
from pathlib import Path
from typing import Callable, TextIO

from . import __version__, edits, fc2, model, paths, plan, state, system
from .client import DeviceError, ReadOnlyError, ScarlettClient, Transport

BACKUPS_KEPT = 50
METER_INTERVAL_S = 0.2
AUTOGAIN_POLL_S = 0.5
SETTLE_S = 0.25  # how long the device gets to react before a change is checked


class CliError(Exception):
    """A problem to report to the person in plain words; exit status 1."""


def fc2_is_running() -> bool:
    """True if Focusrite Control 2 is open."""
    return system.fc2_is_running()


def _open_usb() -> Transport:
    from .usb_transport import UsbError, UsbTransport

    try:
        return UsbTransport.open()
    except UsbError as exc:
        raise CliError(str(exc)) from exc


def _ask_on_terminal(question: str) -> bool:
    if not sys.stdin.isatty():
        raise CliError("this needs a yes; run it again with --yes to go ahead without being asked")
    return input(question).strip().lower() in ("y", "yes")


class Context:
    """Everything a command needs from outside, so tests can replace it."""

    def __init__(
        self,
        out: TextIO,
        err: TextIO,
        connect: Callable[[], Transport] | None = None,
        fc2_running: Callable[[], bool] | None = None,
        ask: Callable[[str], bool] | None = None,
        trace: bool = False,
        dry_run: bool = False,
        sleep: Callable[[float], None] | None = None,
        kernel_cards: Callable[[], list[int]] | None = None,
        allow_untested_firmware: bool = False,
    ):
        self.out = out
        self.allow_untested_firmware = allow_untested_firmware
        self.err = err
        self.trace = trace
        self.dry_run = dry_run
        self.sleep = sleep or time.sleep
        self.ask = ask or _ask_on_terminal
        self._connect = connect or _open_usb
        self._fc2_running = fc2_running or fc2_is_running
        self._kernel_cards = kernel_cards or system.kernel_mixer_cards

    def open_client(self, *, allow_writes: bool = False) -> ScarlettClient:
        if self._fc2_running():
            raise CliError(
                "Focusrite Control 2 is open. It and this tool cannot both talk to the "
                "Scarlett: quit it and try again."
            )
        if self._kernel_cards():  # Linux only: the kernel's own mixer driver has the device
            raise CliError(system.linux_kernel_driver_help())
        client = ScarlettClient(
            self._connect(), allow_writes=allow_writes, allow_untested_firmware=self.allow_untested_firmware
        )
        if self.trace:
            client.trace = lambda line: self.err.write(line + "\n")
        try:
            client.start()
        except Exception:
            client.close()
            raise
        if not client.firmware_proven:
            if self.allow_untested_firmware:
                self.err.write(
                    f"Note: firmware {client.firmware} has not been tested with this tool; "
                    "changes are allowed because of --allow-untested-firmware.\n"
                )
            elif not allow_writes:
                self.err.write(
                    f"Note: firmware {client.firmware} has not been tested with this tool. Reading is fine; "
                    "changes will be refused unless --allow-untested-firmware is put before the command.\n"
                )
        return client

    def print(self, text: str = "") -> None:
        self.out.write(text + "\n")


# --- presets on disk --------------------------------------------------------


_RESERVED_NAMES = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def _check_name(name: str) -> str:
    """A preset name becomes a file name, so it has to be one every system accepts."""
    cleaned = name.strip()
    bad = (
        not cleaned
        or cleaned in (".", "..")
        or cleaned.endswith(".")
        or any(ch in '<>:"/\\|?*' or ord(ch) < 32 for ch in cleaned)
        or cleaned.split(".")[0].lower() in _RESERVED_NAMES
    )
    if bad:
        raise CliError(f"{name!r} is not a usable preset name")
    return cleaned


def _saved_presets() -> dict[str, Path]:
    folder = paths.presets_dir()
    if not folder.is_dir():
        return {}
    return {path.stem: path for path in sorted(folder.glob("*.json"))}


def _pick(name: str, available: dict[str, Path]) -> Path | None:
    if name in available:
        return available[name]
    matches = [key for key in available if key.lower() == name.lower()]
    return available[matches[0]] if len(matches) == 1 else None


def _load_file(path: Path) -> dict:
    try:
        if path.suffix.lower() == ".xml":
            return fc2.load_preset(path)
        return plan.target_from_state(json.loads(path.read_text(encoding="utf-8")))
    except (fc2.PresetError, plan.PlanError) as exc:
        raise CliError(str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise CliError(f"could not read {path}: {exc}") from exc


def _resolve_target(name: str | None, file: str | None) -> dict:
    if file:
        return _load_file(Path(file))
    if not name:
        raise CliError("give a preset name, or --file with a preset file")
    name = name.strip()
    theirs = fc2.list_presets(paths.fc2_presets_dir())
    ours = _saved_presets()
    path = _pick(name, theirs) or _pick(name, ours)
    if path is None:
        known = sorted(set(theirs) | set(ours))
        hint = f" Known presets: {', '.join(known)}." if known else " No presets were found."
        raise CliError(f"there is no preset called {name!r}.{hint}")
    return _load_file(path)


def _print_plan(ctx: Context, target: dict, p: plan.Plan) -> None:
    single = target["source"] == "command"
    indent = "" if single else "  "
    if not single:
        ctx.print(f"Preset {target['name']!r} ({target['source']})")
    if p.empty:
        ctx.print(f"{indent}Already set; nothing to change." if single
                  else f"{indent}The Scarlett already matches it; nothing to change.")
    for line in p.lines:
        ctx.print(f"{indent}{line}")
    for line in p.skipped:
        ctx.print(f"{indent}Not applied: {line}")
    for line in p.cautions:
        ctx.print(f"{indent}CAUTION: {line}")


def _build(current: dict, target: dict) -> plan.Plan:
    try:
        return plan.build_plan(current, target)
    except plan.PlanError as exc:
        raise CliError(str(exc)) from exc


# --- commands ---------------------------------------------------------------


def cmd_show(ctx: Context, args: argparse.Namespace) -> int:
    with ctx.open_client() as client:
        current = state.read_state(client)
    if args.json:
        ctx.print(json.dumps(current, indent=2))
    else:
        ctx.print(state.format_state(current, hardware=args.hardware))
    return 0


def cmd_presets(ctx: Context, args: argparse.Namespace) -> int:
    theirs = fc2.list_presets(paths.fc2_presets_dir())
    ours = _saved_presets()
    ctx.print("Focusrite Control 2 presets:")
    for name in theirs or ["(none found)"]:
        ctx.print(f"  {name}")
    ctx.print("Presets saved by this tool:")
    for name in ours or ["(none)"]:
        ctx.print(f"  {name}")
    return 0


def cmd_save(ctx: Context, args: argparse.Namespace) -> int:
    name = _check_name(args.name)
    target = paths.presets_dir() / f"{name}.json"
    if target.exists() and not args.force:
        raise CliError(f"a saved preset called {name!r} already exists; add --force to replace it")
    with ctx.open_client() as client:
        current = state.read_state(client)
    current["name"] = name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    ctx.print(f"Saved the Scarlett's current settings as {name!r}")
    ctx.print(f"  {target}")
    return 0


def cmd_diff(ctx: Context, args: argparse.Namespace) -> int:
    target = _resolve_target(args.name, args.file)
    with ctx.open_client() as client:
        current = state.read_state(client)
    _print_plan(ctx, target, _build(current, target))
    return 0


def _backup(current: dict, label: str) -> Path:
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    safe = "".join(ch if ch.isalnum() or ch in "-_ " else "_" for ch in label).strip() or "preset"
    path = paths.backups_dir() / f"{stamp} before {safe}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    snapshot = dict(current)
    snapshot["name"] = f"before {label}"
    path.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")
    for old in sorted(path.parent.glob("*.json"))[:-BACKUPS_KEPT]:
        old.unlink(missing_ok=True)
    return path


def _writes(p: plan.Plan) -> tuple:
    """Everything a plan would send, for comparing two plans."""
    return (p.settings, p.routing, p.view, p.split, p.mixes, p.bus, p.output_split, p.sleep_seconds)


def _change(ctx: Context, make_target: Callable[[dict], dict], *, confirm: bool, yes: bool = False) -> int:
    """Read the device, work out the target, show the changes and make them.

    `confirm` is for loading presets: ask first when a change could be loud
    or power a microphone. Single commands do exactly what was typed, so
    they do not ask. Every change saves a backup first, which `undo` loads.
    """
    with ctx.open_client(allow_writes=not ctx.dry_run) as client:
        current = state.read_state(client)
        try:
            target = make_target(current)
        except edits.EditError as exc:
            raise CliError(str(exc)) from exc
        p = _build(current, target)
        _print_plan(ctx, target, p)
        if p.empty:
            return 0
        if ctx.dry_run:
            ctx.print("Dry run: nothing was changed.")
            return 0
        if confirm and p.cautions and not yes and not ctx.ask("Go ahead? [y/N] "):
            ctx.print("Nothing was changed.")
            return 1
        # Read everything a second time and insist on the same answer before writing:
        # a change is worked out from what was read, so a misread must never be written back.
        again = _build(state.read_state(client), target)
        if _writes(again) != _writes(p):
            raise CliError(
                "the Scarlett's settings changed while they were being read, so nothing was changed. "
                "Try again; if it keeps happening, something else is adjusting the Scarlett."
            )
        backup = _backup(current, target["name"])
        plan.apply_plan(client, p)
        # The Scarlett reacts to some changes a moment later (with Safe on it pulls a raised gain
        # back down, for one), so wait before checking, and send what did not stick once more.
        ctx.sleep(SETTLE_S)
        after = state.read_state(client)
        left = _build(after, target)
        if not left.empty:
            plan.apply_plan(client, left)
            ctx.sleep(SETTLE_S)
            after = state.read_state(client)
            left = _build(after, target)
        also = plan.side_effects(current, after, p)
    if also:
        ctx.print("The Scarlett also changed these by itself:")
        for line in also:
            ctx.print(f"  {line}")
    if not left.empty:
        ctx.err.write("scarlettcli: the Scarlett did not take every change. Still different:\n")
        for line in left.lines:
            ctx.err.write(f"  {line}\n")
        if any("gain" in line for line in left.lines):
            ctx.err.write("  With Safe on, the Scarlett moves the gain by itself.\n")
        ctx.err.write(f"  The settings from before are in {backup}\n")
        return 1
    ctx.print("Done. To go back to how it was: scarlettcli undo")
    return 0


def cmd_load(ctx: Context, args: argparse.Namespace) -> int:
    target = _resolve_target(args.name, args.file)
    return _change(ctx, lambda current: target, confirm=True, yes=args.yes)


def cmd_undo(ctx: Context, args: argparse.Namespace) -> int:
    folder = paths.backups_dir()
    backups = sorted(folder.glob("*.json")) if folder.is_dir() else []
    if not backups:
        raise CliError("there is nothing to undo: nothing has been changed with this tool yet")
    target = _load_file(backups[-1])
    return _change(ctx, lambda current: target, confirm=True, yes=args.yes)


def cmd_toggle(ctx: Context, args: argparse.Namespace) -> int:
    first, second = _resolve_target(args.first, None), _resolve_target(args.second, None)

    def pick(current: dict) -> dict:
        return second if _build(current, first).empty else first

    return _change(ctx, pick, confirm=True, yes=args.yes)


def _compare_all(current: dict, available: dict[str, Path]) -> tuple[list[str], dict[str, list[str]], list[str]]:
    """Which presets the Scarlett matches, how the rest differ, and which could not be read."""
    matching, differing, unreadable = [], {}, []
    for name, path in available.items():
        try:
            p = _build(current, _load_file(path))
        except CliError:
            unreadable.append(name)
            continue
        if p.empty:
            matching.append(name)
        else:
            differing[name] = p.lines
    return matching, differing, unreadable


def cmd_current(ctx: Context, args: argparse.Namespace) -> int:
    available = {**_saved_presets(), **fc2.list_presets(paths.fc2_presets_dir())}
    with ctx.open_client() as client:
        current = state.read_state(client)
    matching, differing, unreadable = _compare_all(current, available)
    if matching:
        ctx.print("The Scarlett matches: " + ", ".join(matching))
    else:
        ctx.print("The Scarlett matches none of the presets.")
        # Say how far off each one is, nearest first.
        for name, lines in sorted(differing.items(), key=lambda item: len(item[1])):
            ctx.print(f"  {name!r} differs in {len(lines)} setting{'s' if len(lines) != 1 else ''}:")
            for line in lines[:8]:
                ctx.print(f"    {line}")
            if len(lines) > 8:
                ctx.print(f"    ... and {len(lines) - 8} more")
    for name in unreadable:
        ctx.print(f"  (could not compare with {name!r})")
    return 0 if matching else 1


def _all_presets() -> dict[str, Path]:
    """Every preset by name, in the order `quick` numbers them. Focusrite Control 2's own
    win over a saved one of the same name, as they do for `load`."""
    merged = {**_saved_presets(), **fc2.list_presets(paths.fc2_presets_dir())}
    return dict(sorted(merged.items(), key=lambda item: (item[0].lower(), item[0])))


def _quick_choice(choice: str, names: list[str]) -> str | None:
    """The preset a launcher's typed choice names, or None when it names none for certain.

    Launchers such as Vorssaint's Command Bar run the script whenever typing pauses, so a
    half-typed choice must never load anything: a number counts only when no longer number
    could start with it, and a name only when it is whole and not the start of another
    preset's name (with "Desk" and "Desk + PC", "Desk" is chosen by number).
    """
    if choice.isdigit():
        n = int(choice)
        return names[n - 1] if 1 <= n <= len(names) and n * 10 > len(names) and choice == str(n) else None
    folded = choice.casefold()
    exact = [name for name in names if name.casefold() == folded]
    longer = [name for name in names if name.casefold().startswith(folded) and name.casefold() != folded]
    return exact[0] if len(exact) == 1 and not longer else None


def _quick_change(ctx: Context, make_target: Callable[[dict], dict], chosen: list[str]) -> int:
    """Run a preset change and report it in a line or two, for a launcher's small result
    area or a notification. Loads without asking: choosing the preset was the yes."""
    buffer = io.StringIO()
    real_out, ctx.out = ctx.out, buffer
    try:
        code = _change(ctx, make_target, confirm=True, yes=True)
    finally:
        ctx.out = real_out
    text = buffer.getvalue()
    name = chosen[0] if chosen else "?"
    if ctx.dry_run or code != 0:
        ctx.print(text.rstrip())
        return code
    if "nothing to change" in text:
        ctx.print(f"Already on {name}")
        return 0
    ctx.print(f"Switched to {name}")
    lines = text.splitlines()
    for line in lines:
        if "CAUTION:" in line:
            ctx.print(line.strip())
    if "The Scarlett also changed these by itself:" in text:
        start = lines.index("The Scarlett also changed these by itself:")
        for line in lines[start:]:
            if line.startswith("Done."):
                break
            ctx.print(line)
    return 0


def cmd_quick(ctx: Context, args: argparse.Namespace) -> int:
    words = [word.strip() for word in args.choice if word.strip()]
    presets = _all_presets()
    names = list(presets)
    if len(words) == 2:
        # Switch between two presets, named in full (a launcher's shortcut).
        first, second = (_resolve_target(word, None) for word in words)
        chosen: list[str] = []

        def pick(current: dict) -> dict:
            target = second if _build(current, first).empty else first
            chosen.append(target["name"])
            return target

        return _quick_change(ctx, pick, chosen)
    if len(words) > 2:
        raise CliError("give one preset (a number or a full name), or two to switch between")
    choice = words[0] if words else ""
    picked = _quick_choice(choice, names) if choice and choice.casefold() not in ("list", "status") else None
    if picked is not None:
        target = _load_file(presets[picked])
        return _quick_change(ctx, lambda current: target, [picked])
    # Nothing chosen for certain: say what is on, and how to choose. Changes nothing.
    if not names:
        raise CliError("there are no presets yet: save one, or make one in Focusrite Control 2")
    with ctx.open_client() as client:
        current = state.read_state(client)
    matching, _, _ = _compare_all(current, presets)
    for number, name in enumerate(names, start=1):
        ctx.print(f"{number}  {name}" + ("   <- on now" if name in matching else ""))
    if choice and choice.casefold() not in ("list", "status"):
        ctx.print(f"Nothing changed: {choice!r} is not one preset for certain. Type its number.")
    return 0


def cmd_delete(ctx: Context, args: argparse.Namespace) -> int:
    path = _saved_presets().get(_check_name(args.name))
    if path is None:
        raise CliError(
            f"there is no preset called {args.name!r} saved by this tool "
            "(Focusrite Control 2's own presets are never deleted from here)"
        )
    path.unlink()
    ctx.print(f"Deleted the saved preset {path.stem!r}")
    return 0


def cmd_input(ctx: Context, args: argparse.Namespace) -> int:
    if not args.words:
        with ctx.open_client() as client:
            ctx.print("\n".join(state.format_inputs(state.read_state(client))))
        return 0
    return _change(ctx, lambda current: edits.input_edit(current, args.words), confirm=False)


def cmd_mix(ctx: Context, args: argparse.Namespace) -> int:
    if not args.words:
        with ctx.open_client() as client:
            ctx.print("\n".join(state.format_mixer(state.read_state(client))))
        return 0
    return _change(ctx, lambda current: edits.mix_edit(current, args.words), confirm=False)


def cmd_route(ctx: Context, args: argparse.Namespace) -> int:
    if not args.words:
        with ctx.open_client() as client:
            ctx.print("\n".join(state.format_routing(state.read_state(client))))
        return 0
    if args.words[0].lower() == "split":
        if len(args.words) != 3:
            raise CliError("usage: route split <output pair> on|off, for example: route split 'output 3-4' on")
        try:
            target = edits.output_split_edit(args.words[1], args.words[2])
        except edits.EditError as exc:
            raise CliError(str(exc)) from exc
        return _change(ctx, lambda current: target, confirm=False)
    if len(args.words) != 2:
        raise CliError("usage: route <destination> <source>, for example: route 'output 3-4' 'mix a'")
    return _change(ctx, lambda current: edits.route_edit(current, *args.words), confirm=False)


def cmd_brightness(ctx: Context, args: argparse.Namespace) -> int:
    try:
        target = edits.brightness_edit(args.level)
    except edits.EditError as exc:
        raise CliError(str(exc)) from exc
    return _change(ctx, lambda current: target, confirm=False)


def cmd_sleep(ctx: Context, args: argparse.Namespace) -> int:
    try:
        target = edits.sleep_edit(args.time)
    except edits.EditError as exc:
        raise CliError(str(exc)) from exc
    return _change(ctx, lambda current: target, confirm=False)


def _autogain_inputs(text: str) -> list[int]:
    value = text.lower().replace(" ", "")
    if value in ("both", "all", "1-2", "1+2", "1,2"):
        return list(range(model.PREAMP_INPUTS))
    if value.isdigit() and 1 <= int(value) <= model.PREAMP_INPUTS:
        return [int(value) - 1]
    raise CliError(f"Auto Gain works on input 1, input 2 or both, not {text!r}")


def cmd_autogain(ctx: Context, args: argparse.Namespace) -> int:
    """Start Auto Gain and wait for the Scarlett to finish listening."""
    cancel = args.input.lower() == "cancel"
    picked = list(range(model.PREAMP_INPUTS)) if cancel else _autogain_inputs(args.input)
    names_text = " and ".join(str(i + 1) for i in picked)
    with ctx.open_client(allow_writes=not ctx.dry_run) as client:
        current = state.read_state(client)
        running = [i for i in picked if current["inputs"][str(i + 1)]["autogain"]]
        if cancel:
            if not running:
                ctx.print("Auto Gain is not running.")
                return 0
            if ctx.dry_run:
                ctx.print("Dry run: Auto Gain would be cancelled. Nothing was changed.")
                return 0
            for i in running:
                client.set_autogain(i, False)
            ctx.print("Auto Gain cancelled; the Scarlett puts the gain back to what it was.")
            return 0
        if running:
            raise CliError("Auto Gain is already running; wait for it, or: scarlettcli autogain cancel")
        for i in picked:
            ctx.print(f"Input {i + 1}: gain is {current['inputs'][str(i + 1)]['gain']} dB")
        ctx.print(
            f"Auto Gain listens to input {names_text} for about {model.AUTOGAIN_SECONDS} seconds and then sets "
            "the gain itself. Play or speak as you will when recording."
        )
        ctx.print("CAUTION: the gain can go up a long way; turn monitors down if this input is in a mix")
        if ctx.dry_run:
            ctx.print("Dry run: nothing was changed.")
            return 0
        _backup(current, f"autogain {args.input}")
        for i in picked:
            client.set_autogain(i, True)
        finished = stopped_by_user = False
        try:
            for _ in range(int((model.AUTOGAIN_SECONDS + 15) / AUTOGAIN_POLL_S)):
                ctx.sleep(AUTOGAIN_POLL_S)
                flags = client.get_setting(model.SETTING_AUTOGAIN)
                if not any(flags[i] for i in picked):
                    finished = True
                    break
        except KeyboardInterrupt:
            stopped_by_user = True
        finally:
            if not finished:  # timed out, or Ctrl-C: never leave it listening
                for i in picked:
                    client.set_autogain(i, False)
        if stopped_by_user:
            ctx.print("Auto Gain cancelled; the Scarlett puts the gain back to what it was.")
            return 1
        if not finished:
            raise CliError("Auto Gain did not finish, so it was cancelled")
        ctx.sleep(SETTLE_S)
        after = state.read_state(client)
        codes = client.get_setting(model.SETTING_AUTOGAIN_STATUS)
    failed = False
    for i in picked:
        outcome, words = model.AUTOGAIN_RESULTS.get(codes[i], ("failed", f"unknown result {codes[i]}"))
        was, now = current["inputs"][str(i + 1)]["gain"], after["inputs"][str(i + 1)]["gain"]
        if outcome == "ok":
            ctx.print(f"Input {i + 1}: gain {was} dB -> {now} dB ({words})")
        else:
            failed = True
            ctx.print(f"Input {i + 1}: Auto Gain did not set the gain: {words}. Gain is {now} dB.")
    touched = plan.Plan(settings=[(model.SETTING_GAIN, i, 0) for i in picked])
    also = plan.side_effects(current, after, touched)
    if also:
        ctx.print("The Scarlett also changed these by itself:")
        for line in also:
            ctx.print(f"  {line}")
    if any(current["inputs"][str(i + 1)]["gain"] != after["inputs"][str(i + 1)]["gain"] for i in picked):
        ctx.print("To go back to the gain from before: scarlettcli undo")
    return 1 if failed else 0


def cmd_autogain_target(ctx: Context, args: argparse.Namespace) -> int:
    try:
        target = edits.autogain_target_edit(args.mean, args.peak)
    except edits.EditError as exc:
        raise CliError(str(exc)) from exc
    return _change(ctx, lambda current: target, confirm=False)


def cmd_meters(ctx: Context, args: argparse.Namespace) -> int:
    with ctx.open_client() as client:
        if args.json:
            ctx.print(json.dumps(state.read_meters(client), indent=2))
            return 0
        redraw = args.watch and getattr(ctx.out, "isatty", lambda: False)() and system.terminal_can_redraw()
        lines = 0
        try:
            while True:
                block = ["Levels (dBFS; only signals that are routed somewhere)"] + state.format_meters(
                    state.read_meters(client)
                )
                if redraw and lines:
                    ctx.out.write(f"\x1b[{lines}A")
                ctx.print("\n".join(block))
                lines = len(block)
                if not args.watch:
                    return 0
                ctx.sleep(METER_INTERVAL_S)
        except KeyboardInterrupt:
            return 0


def cmd_doctor(ctx: Context, args: argparse.Namespace) -> int:
    """Say what this tool can see on this computer. Talks to nothing and changes nothing."""
    from .usb_transport import find_libusb

    for line in system.doctor_lines(
        __version__,
        paths.fc2_presets_dir(),
        paths.data_dir(),
        find_libusb,
        fc2_running=ctx._fc2_running,
        kernel_cards=ctx._kernel_cards,
    ):
        ctx.print(line)
    return 0


def cmd_devmap(ctx: Context, args: argparse.Namespace) -> int:
    with ctx.open_client() as client:
        text = client.get_devmap_json()
    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        ctx.print(f"Wrote the device map ({len(text)} characters) to {target}")
    else:
        ctx.print(text)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scarlettcli",
        description="Control a Focusrite Scarlett 4i4 4th Gen from the command line.",
    )
    parser.add_argument("--version", action="version", version=f"scarlettcli {__version__}")
    parser.add_argument("--trace", action="store_true", help="print every command sent to the device")
    parser.add_argument(
        "-n", "--dry-run", action="store_true", help="show what a command would change, but change nothing"
    )
    parser.add_argument(
        "--allow-untested-firmware",
        action="store_true",
        help="allow changes on a firmware version this tool has not been tested with (at your own risk)",
    )
    sub = parser.add_subparsers(dest="command", metavar="command")

    show = sub.add_parser("show", help="read and print every setting (changes nothing)")
    show.add_argument("--json", action="store_true", help="print as JSON")
    show.add_argument("--hardware", action="store_true", help="also print the internal routing and raw mixer levels")
    show.set_defaults(func=cmd_show)

    presets = sub.add_parser("presets", help="list the presets that can be loaded")
    presets.set_defaults(func=cmd_presets)

    diff = sub.add_parser("diff", help="show what loading a preset would change (changes nothing)")
    diff.add_argument("name", nargs="?")
    diff.add_argument("--file", help="a preset file: Focusrite Control 2 .xml or this tool's .json")
    diff.set_defaults(func=cmd_diff)

    load = sub.add_parser("load", help="load a preset onto the Scarlett")
    load.add_argument("name", nargs="?")
    load.add_argument("--file", help="a preset file: Focusrite Control 2 .xml or this tool's .json")
    load.add_argument("--yes", action="store_true", help="never ask, even when 48V or a louder mix is involved")
    load.set_defaults(func=cmd_load)

    undo = sub.add_parser("undo", help="put back the settings from before the last change")
    undo.add_argument("--yes", action="store_true", help="never ask")
    undo.set_defaults(func=cmd_undo)

    save = sub.add_parser("save", help="save the current settings as a preset (changes nothing on the device)")
    save.add_argument("name")
    save.add_argument("--force", action="store_true", help="replace a saved preset of the same name")
    save.set_defaults(func=cmd_save)

    toggle = sub.add_parser("toggle", help="switch between two presets: load the second if the first is on, else the first")
    toggle.add_argument("first")
    toggle.add_argument("second")
    toggle.add_argument("--yes", action="store_true", help="never ask")
    toggle.set_defaults(func=cmd_toggle)

    current = sub.add_parser("current", help="say which presets the Scarlett matches right now (changes nothing)")
    current.set_defaults(func=cmd_current)

    quick = sub.add_parser(
        "quick",
        help="for launchers (Vorssaint, Shortcuts, Stream Deck): list presets numbered, load one by number, "
        "or switch between two; short output, no questions",
    )
    quick.add_argument("choice", nargs="*", help="nothing or 'list'; a number or full name; or two names to switch between")
    quick.set_defaults(func=cmd_quick)

    delete = sub.add_parser("delete", help="delete a preset saved by this tool (changes nothing on the device)")
    delete.add_argument("name")
    delete.set_defaults(func=cmd_delete)

    inp = sub.add_parser(
        "input", help="change an input: input 1 gain 30 | 48v on | air presence | level inst | safe on; input 3 boost 6"
    )
    inp.add_argument("words", nargs="*", metavar="setting")
    inp.set_defaults(func=cmd_input)

    mix = sub.add_parser(
        "mix",
        help="change a mix: mix A mute|unmute|solo|unsolo <channel>; mix A level <channel> <dB|off>; "
        "mix A pan <channel> <centre|L50|R50>; mix A level <dB|off> and mix A mute|unmute for the whole mix; "
        "mix split <pair> on|off",
    )
    mix.add_argument("words", nargs="*", metavar="setting")
    mix.set_defaults(func=cmd_mix)

    route = sub.add_parser(
        "route",
        help="send a source to an output: route 'output 3-4' 'mix a'; "
        "show a pair as two mono outputs in the app: route split 'output 3-4' on",
    )
    route.add_argument("words", nargs="*", metavar="name")
    route.set_defaults(func=cmd_route)

    brightness = sub.add_parser("brightness", help="front panel brightness: high, medium or low")
    brightness.add_argument("level")
    brightness.set_defaults(func=cmd_brightness)

    sleep = sub.add_parser("sleep", help="when the front panel lights go out: off, on (10 minutes), 30m, 90s, 2h")
    sleep.add_argument("time")
    sleep.set_defaults(func=cmd_sleep)

    run_autogain = sub.add_parser("autogain", help="let the Scarlett set an input's gain by listening: autogain 1|2|both|cancel")
    run_autogain.add_argument("input")
    run_autogain.set_defaults(func=cmd_autogain)

    autogain = sub.add_parser("autogain-target", help="the levels Auto Gain aims for, in dBFS")
    autogain.add_argument("--mean", type=int)
    autogain.add_argument("--peak", type=int)
    autogain.set_defaults(func=cmd_autogain_target)

    meters = sub.add_parser("meters", help="show signal levels (changes nothing)")
    meters.add_argument("--watch", action="store_true", help="keep updating until Ctrl-C")
    meters.add_argument("--json", action="store_true", help="print one reading as JSON")
    meters.set_defaults(func=cmd_meters)

    doctor = sub.add_parser(
        "doctor", help="say what this tool can see on this computer: USB, drivers, the app (changes nothing)"
    )
    doctor.set_defaults(func=cmd_doctor)

    devmap = sub.add_parser("devmap", help="print the device's own description of itself (changes nothing)")
    devmap.add_argument("--out", help="write it to this file instead")
    devmap.set_defaults(func=cmd_devmap)

    return parser


def main(
    argv: list[str] | None = None,
    *,
    out: TextIO | None = None,
    err: TextIO | None = None,
    connect: Callable[[], Transport] | None = None,
    fc2_running: Callable[[], bool] | None = None,
    ask: Callable[[str], bool] | None = None,
    sleep: Callable[[float], None] | None = None,
    kernel_cards: Callable[[], list[int]] | None = None,
) -> int:
    if out is None and err is None:
        for stream in (sys.stdout, sys.stderr):  # a Windows console in an old code page must not stop the tool
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(errors="replace")
    out = out or sys.stdout
    err = err or sys.stderr
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help(out)
        return 2
    ctx = Context(
        out, err, connect=connect, fc2_running=fc2_running, ask=ask, trace=args.trace, dry_run=args.dry_run, sleep=sleep,
        kernel_cards=kernel_cards, allow_untested_firmware=args.allow_untested_firmware,
    )
    try:
        return args.func(ctx, args)
    except (CliError, DeviceError, ReadOnlyError) as exc:
        err.write(f"scarlettcli: {exc}\n")
        return 1
    except Exception as exc:  # USB-level failures from the transport
        if type(exc).__name__ == "UsbError":
            err.write(f"scarlettcli: {exc}\n")
            return 1
        raise
