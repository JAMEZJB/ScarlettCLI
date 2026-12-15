# SPDX-License-Identifier: GPL-2.0-only
"""What a Scarlett 4i4 4th Gen looks like to the protocol.

The routing IDs and mixer scale are ported from the Linux driver
sound/usb/mixer_scarlett2.c (GPL-2.0) and checked against the device's own
map at connect time. Where each setting lives comes from that map alone.

Naming follows Focusrite Control 2, because its presets are what this tool
loads: the six mono hardware mixes are its three stereo mixes
(Mix A = hardware mixes 0 and 1, Mix B = 2 and 3, Mix C = 4 and 5).
"""

from __future__ import annotations

import math

VENDOR_ID = 0x1235
PRODUCT_ID = 0x821A
MODEL_NAME = "Scarlett 4i4 4th Gen"

# Firmware versions every command has been run on with a real device. On any other
# version the tool still reads, but refuses to change anything unless the user passes
# --allow-untested-firmware: a firmware update can move or redefine settings.
PROVEN_FIRMWARE = frozenset({2452})

# Names of the settings this tool reads, as the device map calls them.
# Their offsets come from the device map (devmap.py), never from here: the
# layout moves between firmware versions. (The table in the Linux driver is
# 8 bytes out for firmware 2452, for example.)
SETTING_LEVEL = "instInput"
SETTING_AIR = "inputAir"
SETTING_PHANTOM = "enablePhantomPower"
SETTING_GAIN = "preampInputGain"
SETTING_SAFE = "clipSafe"
SETTING_AUTOGAIN = "autogainInProgress"
SETTING_AUTOGAIN_STATUS = "autogainExitStatus"
SETTING_AG_MEAN = "meanTargetNegDBFS"
SETTING_AG_PEAK = "peakTargetNegDBFS"
SETTING_SELECT = "selectedInput"
SETTING_LINK = "inputChannelsLink"
SETTING_LINE_BOOST = "lineBoost"
SETTING_BRIGHTNESS = "brightness"
SETTING_FP_SLEEP = "frontPanelSleep"
SETTING_FP_SLEEP_TIME = "frontPanelSleepTime"
SETTING_OUTPUT_VOL = "outputVol"
SETTING_MSD = "enableMSD"
SETTING_POWER_EXT = "usb2Selected"
SETTING_POWER_LOW = "inLowVoltageState"
SETTING_MIXER_STATE = "mixerState"
SETTING_MIX_BUS_STATES = "mixBusStates"
SETTING_MIXER_SPLIT = "mixerSplitToMono"
SETTING_OUTPUT_SPLIT = "splitToMono"
# Read-only reports and device-wide switches (names from the device map).
SETTING_JACKS = "inputTRSPresent"
SETTING_STANDALONE = "enableStandalone"
SETTING_PHANTOM_PERSIST = "enablePhantomPersist"
SETTING_POWER_CYCLES = "powerCycleCounter"
SETTING_SECONDS_ON = "totalSecondsCounter"

# Settings the device stores as 0x02/0x03 while it mutes during a change.
MUTEABLE_SETTINGS = frozenset({SETTING_LEVEL, SETTING_PHANTOM})

# Messages (DATA_CMD values) this tool may ever send, by the setting they
# belong to. Anything else is refused. In particular never: 4 and 35 (flash
# control), 7 (factory test mode), 19 (reset). 6 (save settings) is sent only after the two
# device switches below, by client.set_device_switch.
SAFE_ACTIVATE_VALUES = frozenset({11, 12, 13, 14, 15, 16, 17, 23, 24, 36, 37, 38, 39})
# Starting or cancelling Auto Gain has its own message, sent only by the auto gain command.
AUTOGAIN_ACTIVATE = 10
# Settings that have no message of their own: written as plain data, then kept by asking the
# device to save its settings (DATA_CMD 6), as the Linux driver does on the models that offer them.
CONFIG_SAVE_ACTIVATE = 6
DEVICE_SWITCHES = {"standalone": "enableStandalone", "phantom_persist": "enablePhantomPersist"}
SLEEP_TIME_MAX_S = 86400  # 24 hours, the limit the Linux driver uses
# What the device says about the last Auto Gain run (its own names, from the device map).
AUTOGAIN_RESULTS = {
    0: ("ok", "gain set"),
    1: ("ok", "gain set; the signal's loud and quiet parts are far apart"),
    2: ("ok", "gain set to the lowest it goes; the signal is very loud"),
    3: ("failed", "no usable signal was heard"),
    4: ("failed", "the signal is too quiet even at the highest gain"),
    5: ("failed", "the signal clipped"),
    6: ("cancelled", "cancelled"),
    7: ("never", "has not run"),
}
SLEEP_DEFAULT_S = 600  # what Focusrite Control 2 sets for "Automatically turn off LEDs"
AUTOGAIN_PEAK_ABOVE_MEAN = 6  # the app sets the peak target 6 dB above the mean target
AUTOGAIN_SECONDS = 10  # how long the Scarlett listens (Focusrite's user guide)


def decode_muteable(value: int) -> int:
    """Settings stored with a mute bit: xor bits 0 and 1 to get the state."""
    return (value ^ (value >> 1)) & 1


# --- Enumerations ---------------------------------------------------------

LEVEL_NAMES = ("line", "inst")
AIR_NAMES = ("off", "presence", "presence+drive")
BRIGHTNESS_NAMES = ("high", "medium", "low")
AUTOGAIN_STATUS_NAMES = (
    "Running",
    "Success",
    "SuccessDRover",
    "WarnMinGainLimit",
    "FailDRunder",
    "FailMaxGainLimit",
    "FailClipped",
    "Cancelled",
    "Root",
    "Invalid",
)

PREAMP_INPUTS = 2  # inputs 1 and 2 have the preamp controls
GAIN_MAX = 70
LINE_BOOST_DB = (0, 6, 12)  # inputs 3 and 4
STEREO_MIXES = 3


def autogain_status_name(switch: int, raw_status: int) -> str:
    if switch:
        return AUTOGAIN_STATUS_NAMES[0]
    index = raw_status + 1
    if index < len(AUTOGAIN_STATUS_NAMES) - 1:
        return AUTOGAIN_STATUS_NAMES[index]
    return AUTOGAIN_STATUS_NAMES[-1]


# --- Ports and routing -----------------------------------------------------

PORT_NONE = 0x000
PORT_ANALOGUE = 0x080
PORT_MIX = 0x300
PORT_PCM = 0x600

ANALOGUE_INPUTS = 4
ANALOGUE_OUTPUTS = 6  # outputs 5 and 6 are the headphones
MIX_SOURCES = 8  # 6 mono mix outputs, then 2 DSP outputs
MIX_DESTS = 12  # 10 mixer inputs, then 2 DSP inputs
PCM_SOURCES = 6  # what the computer plays
PCM_DESTS = 6  # what the computer records; 5 and 6 are Loopback
DSP_COUNT = 2

NUM_MIXES = MIX_SOURCES - DSP_COUNT  # 6 mono mixes
NUM_MIX_INPUTS = MIX_DESTS - DSP_COUNT  # 10 mixer inputs
NUM_MUX_DESTS = ANALOGUE_OUTPUTS + MIX_DESTS + PCM_DESTS  # 24

# Order the device expects destinations in for SET_MUX: (port base, start, count).
MUX_ASSIGNMENT = (
    (PORT_MIX, 10, 2),
    (PORT_PCM, 0, 6),
    (PORT_MIX, 0, 10),
    (PORT_ANALOGUE, 0, 6),
)
MUX_TABLES = 3  # one per sample-rate band

STEREO_MIX_NAMES = ("Mix A", "Mix B", "Mix C")

# What feeds each of the ten mixer inputs, in Focusrite Control 2's words.
# Inputs 1 and 2 arrive after the DSP (Air, Safe); the routing is fixed.
MIXER_CHANNEL_NAMES = (
    "Analogue 1",
    "Analogue 2",
    "Analogue 3",
    "Analogue 4",
    "Playback 1",
    "Playback 2",
    "Playback 3",
    "Playback 4",
    "Playback 5",
    "Playback 6",
)
# The hardware source each mixer input must be fed from for the above to hold.
MIXER_CHANNEL_SOURCES = (0x306, 0x307, 0x082, 0x083, 0x600, 0x601, 0x602, 0x603, 0x604, 0x605)
# Mixer inputs come in stereo pairs that can be split to mono: pair = channel // 2.
MIXER_PAIR_NAMES = ("Analogue 1-2", "Analogue 3-4", "Playback 1-2", "Playback 3-4", "Playback 5-6")
OUTPUT_PAIR_NAMES = ("Output 1-2", "Output 3-4", "Headphones", "Loopback")
MIXER_VIEW_OFF = -128  # level meaning "not in this mix"


def mix_name(index: int) -> str:
    """Name of mono hardware mix `index` (0..5) in Focusrite Control 2 terms."""
    return f"{STEREO_MIX_NAMES[index // 2]} {'L' if index % 2 == 0 else 'R'}"


def source_name(port_id: int) -> str:
    """Name of a routing source from its hardware ID."""
    if port_id == PORT_NONE:
        return "Off"
    if PORT_ANALOGUE <= port_id < PORT_ANALOGUE + ANALOGUE_INPUTS:
        return f"Analogue {port_id - PORT_ANALOGUE + 1}"
    if PORT_MIX <= port_id < PORT_MIX + MIX_SOURCES:
        n = port_id - PORT_MIX
        return mix_name(n) if n < NUM_MIXES else f"DSP {n - NUM_MIXES + 1}"
    if PORT_PCM <= port_id < PORT_PCM + PCM_SOURCES:
        return f"Playback {port_id - PORT_PCM + 1}"
    return f"Unknown 0x{port_id:03x}"


def dest_name(port_id: int) -> str:
    """Name of a routing destination from its hardware ID."""
    if PORT_ANALOGUE <= port_id < PORT_ANALOGUE + ANALOGUE_OUTPUTS:
        n = port_id - PORT_ANALOGUE
        if n < 4:
            return f"Output {n + 1}"
        return "Headphone L" if n == 4 else "Headphone R"
    if PORT_MIX <= port_id < PORT_MIX + MIX_DESTS:
        n = port_id - PORT_MIX
        return f"Mixer Input {n + 1}" if n < NUM_MIX_INPUTS else f"DSP Input {n - NUM_MIX_INPUTS + 1}"
    if PORT_PCM <= port_id < PORT_PCM + PCM_DESTS:
        n = port_id - PORT_PCM
        return f"Record {n + 1}" if n < 4 else f"Loopback {n - 3}"
    return f"Unknown 0x{port_id:03x}"


def all_source_ids() -> list[int]:
    ids = [PORT_NONE]
    ids += [PORT_ANALOGUE + i for i in range(ANALOGUE_INPUTS)]
    ids += [PORT_MIX + i for i in range(MIX_SOURCES)]
    ids += [PORT_PCM + i for i in range(PCM_SOURCES)]
    return ids


def all_dest_ids() -> list[int]:
    """Every routing destination, in the order the device wants for SET_MUX."""
    ids: list[int] = []
    for base, start, count in MUX_ASSIGNMENT:
        ids += [base + start + i for i in range(count)]
    return ids


_SOURCE_BY_NAME = {source_name(i).lower(): i for i in all_source_ids()}
_DEST_BY_NAME = {dest_name(i).lower(): i for i in all_dest_ids()}


def source_id(name: str) -> int:
    try:
        return _SOURCE_BY_NAME[name.strip().lower()]
    except KeyError:
        raise ValueError(f"unknown routing source: {name!r}") from None


def dest_id(name: str) -> int:
    try:
        return _DEST_BY_NAME[name.strip().lower()]
    except KeyError:
        raise ValueError(f"unknown routing destination: {name!r}") from None


def is_valid_source(port_id: int) -> bool:
    return port_id in _SOURCE_BY_NAME.values()


def is_valid_dest(port_id: int) -> bool:
    return port_id in _DEST_BY_NAME.values()


def decode_mux_entry(entry: int) -> tuple[int, int]:
    """Split one 32-bit routing entry into (destination ID, source ID)."""
    return entry & 0xFFF, (entry >> 12) & 0xFFF


def encode_mux_entry(dest: int, source: int) -> int:
    return (dest & 0xFFF) | ((source & 0xFFF) << 12)


# --- Mixer levels ----------------------------------------------------------

MIX_UNITY = 8192  # raw value for 0 dB
MIX_RAW_MAX = 32612  # raw value for +12 dB, the most the driver ever sends
MIX_DB_MAX = 12.0
MIX_DB_OFF = float("-inf")


def mix_raw_to_db(raw: int) -> float:
    """Convert a raw mixer value to dB; 0 is off (-inf)."""
    if raw <= 0:
        return MIX_DB_OFF
    return 20.0 * math.log10(raw / MIX_UNITY)


def mix_db_to_raw(db: float) -> int:
    """Convert dB to a raw mixer value, clamped to the range the device takes."""
    if db == MIX_DB_OFF or db <= -128.0:
        return 0
    if db > MIX_DB_MAX:
        raise ValueError(f"mixer level {db} dB is above the +{MIX_DB_MAX:g} dB maximum")
    return min(MIX_RAW_MAX, int(MIX_UNITY * math.pow(10.0, db / 20.0)))


# --- how Focusrite Control 2 stores its mixer screen -------------------------
# All of this was read back from a real 4i4 after moving the controls in the app.

MIXER_LEVEL_MAX = 6  # faders (channels and a mix's own) go from off, through 0 dB, up to +6 dB

# Output pairs in the order of the device's splitToMono flags.
OUTPUT_PAIR_NAMES = ("Output 1-2", "Output 3-4", "Headphones", "Loopback")
OUTPUT_PAIR_DESTS = (
    (PORT_ANALOGUE, PORT_ANALOGUE + 1),
    (PORT_ANALOGUE + 2, PORT_ANALOGUE + 3),
    (PORT_ANALOGUE + 4, PORT_ANALOGUE + 5),
    (PORT_PCM + 4, PORT_PCM + 5),
)


def pan_to_stored(percent: int) -> int:
    """Pan as people say it (-100 hard left .. 100 hard right) to the byte the device keeps."""
    if not -100 <= percent <= 100:
        raise ValueError("pan is from -100 (left) to 100 (right)")
    return math.floor(percent * 1.275)


def stored_to_pan(stored: int) -> int:
    """The device's pan byte (-128..127) back to -100..100."""
    if not -128 <= stored <= 127:
        raise ValueError("stored pan out of range")
    return max(-100, min(100, math.ceil(stored / 1.275)))


def pan_gains(percent: int, *, mono: bool) -> tuple[float, float]:
    """What a pan position does to a channel's level, as (left, right) multipliers.

    A mono channel (its pair is split to mono) uses a constant-power law: 3 dB
    down on both sides at the centre, full level on one side when hard over.
    A stereo pair uses balance: (left member, right member), where the side
    panned towards stays at full level and the other follows the same cosine
    curve. Exactly at the centre both members are at full level.
    """
    p = percent / 100.0
    if mono:
        angle = (p + 1.0) * math.pi / 4.0
        return math.cos(angle), math.sin(angle)
    if percent == 0:
        return 1.0, 1.0
    quiet = math.cos((1.0 + abs(p)) * math.pi / 4.0)
    return (quiet, 1.0) if p > 0 else (1.0, quiet)
