"""Named car profiles: which speaker is on which output.

The DSP protocol has no per-channel name, type, or location, so the app used
to show the built-in 3-way layout again on every launch. A profile keeps
those eight names, types, and locations on this computer, plus which channel
pairs share an EQ and crossover and the names of the mixer inputs. It is not a tune:
levels, EQ, crossovers and the rest still live on the DSP and in tune files.

One computer and one USB cable tune more than one vehicle, so a profile is
chosen by the name the user gave it. Nothing is inferred from the adapter.
"""
from __future__ import annotations

import json
import os
import secrets
import sys
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from . import protocol as P
from .device import DEFAULT_LOCATIONS, DEFAULT_NAMES, DEFAULT_ROLES, LOCATION_IDS, ROLES

# Names a stock car was given before they followed the location label.
_LEGACY_STOCK_NAMES = ("Front L tweeter", "Front R tweeter", "Front L mid", "Front R mid",
                       "Front L woofer", "Front R woofer", "Sub 1", "Sub 2")

PROFILE_NAME_MAX = 40
CHANNEL_NAME_MAX = 40
FILENAME = "car-profiles.json"
DEFAULT_PROFILE_NAME = "My car"


def config_dir() -> str:
    """Where this app keeps its own files (car profiles, phone-mic certificate)."""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    path = os.path.join(base, "DSP Tuner")
    os.makedirs(path, exist_ok=True)
    return path


def clean_profile_name(name: str) -> str:
    return _clean_text(name, PROFILE_NAME_MAX)


def clean_channel_name(name: str, fallback: str) -> str:
    return _clean_text(name, CHANNEL_NAME_MAX) or fallback


def _clean_text(name: str, limit: int) -> str:
    text = "".join(ch for ch in (name or "") if ch.isprintable())
    return " ".join(text.split())[:limit]


def _new_id() -> str:
    return secrets.token_hex(8)


@dataclass
class ChannelLayout:
    name: str
    role: str
    location: str


EQ_PAIRS = 4   # CH1+2, CH3+4, CH5+6, CH7+8


def default_eq_links() -> List[bool]:
    return [False] * EQ_PAIRS


def default_input_names() -> List[str]:
    return [f"Input {i}" for i in range(1, P.NUM_ANALOG_INPUTS + 1)]


@dataclass
class CarProfile:
    id: str
    name: str
    channels: List[ChannelLayout]
    eq_links: List[bool] = field(default_factory=default_eq_links)
    inputs: List[str] = field(default_factory=default_input_names)


def default_channels() -> List[ChannelLayout]:
    return [ChannelLayout(n, r, loc) for n, r, loc in zip(DEFAULT_NAMES, DEFAULT_ROLES, DEFAULT_LOCATIONS)]


def _parse_channels(raw) -> Tuple[List[ChannelLayout], bool]:
    """Eight layouts. Broken entries fall back to the built-in 3-way defaults."""
    fixed = not isinstance(raw, list) or len(raw) != len(DEFAULT_NAMES)
    rows: Sequence = raw if isinstance(raw, list) else []
    out: List[ChannelLayout] = []
    defaults = list(zip(DEFAULT_NAMES, DEFAULT_ROLES, DEFAULT_LOCATIONS))
    for i, (fallback_name, fallback_role, fallback_loc) in enumerate(defaults):
        name, role, location = fallback_name, fallback_role, fallback_loc
        row = rows[i] if i < len(rows) and isinstance(rows[i], dict) else None
        if row is None:
            fixed = True
        else:
            got_name = row.get("name")
            got_role = row.get("role")
            got_loc = row.get("location")
            if isinstance(got_name, str) and _clean_text(got_name, CHANNEL_NAME_MAX):
                name = clean_channel_name(got_name, fallback_name)
                if name != got_name:
                    fixed = True
            else:
                fixed = True
            if isinstance(got_role, str) and got_role in ROLES:
                role = got_role
            else:
                fixed = True
            if isinstance(got_loc, str) and got_loc in LOCATION_IDS:
                location = got_loc
            else:
                fixed = True
        if (i < len(_LEGACY_STOCK_NAMES) and name == _LEGACY_STOCK_NAMES[i]
                and location == fallback_loc and name != fallback_name):
            name = fallback_name
            fixed = True
        out.append(ChannelLayout(name, role, location))
    return out, fixed


def _parse_eq_links(raw) -> Tuple[List[bool], bool]:
    if isinstance(raw, list) and len(raw) == EQ_PAIRS and all(isinstance(x, bool) for x in raw):
        return list(raw), False
    return default_eq_links(), True


def _parse_inputs(raw) -> Tuple[List[str], bool]:
    defaults = default_input_names()
    rows: Sequence = raw if isinstance(raw, list) else []
    fixed = not isinstance(raw, list) or len(raw) != len(defaults)
    out: List[str] = []
    for i, fallback in enumerate(defaults):
        got = rows[i] if i < len(rows) else None
        if isinstance(got, str) and _clean_text(got, CHANNEL_NAME_MAX):
            name = clean_channel_name(got, fallback)
            if name != got:
                fixed = True
            out.append(name)
        else:
            fixed = True
            out.append(fallback)
    return out, fixed


def _parse_profile(item) -> Tuple[Optional[CarProfile], bool]:
    if not isinstance(item, dict):
        return None, True
    pid = item.get("id")
    raw_name = item.get("name")
    name = clean_profile_name(raw_name if isinstance(raw_name, str) else "")
    if not isinstance(pid, str) or not pid or not name:
        return None, True
    channels, fixed = _parse_channels(item.get("channels"))
    links, links_fixed = _parse_eq_links(item.get("eq_links"))
    inputs, inputs_fixed = _parse_inputs(item.get("inputs"))
    if isinstance(raw_name, str) and name != raw_name:
        fixed = True
    return CarProfile(pid, name, channels, links, inputs), fixed or links_fixed or inputs_fixed


class ProfileStore:
    """The car profiles saved on this computer, and which one is in use."""

    def __init__(self, path: str):
        self.path = path
        self.profiles: List[CarProfile] = []
        self.active_id = ""
        self.replaced_unreadable = False

    @classmethod
    def open(cls, directory: str) -> "ProfileStore":
        os.makedirs(directory, exist_ok=True)
        store = cls(os.path.join(directory, FILENAME))
        store.load()
        return store

    def load(self) -> None:
        if not os.path.exists(self.path):
            self._seed()
            self.save()
            return
        try:
            with open(self.path, encoding="utf-8") as fh:
                raw = json.load(fh)
            self._from_dict(raw)
        except (OSError, json.JSONDecodeError, UnicodeError, ValueError, TypeError):
            self._seed()
            self.replaced_unreadable = True
            try:
                self.save()
            except OSError:
                pass

    def _seed(self) -> None:
        profile = CarProfile(_new_id(), DEFAULT_PROFILE_NAME, default_channels())
        self.profiles = [profile]
        self.active_id = profile.id

    def _from_dict(self, raw: dict) -> None:
        if not isinstance(raw, dict) or not isinstance(raw.get("profiles"), list):
            raise ValueError("car profile file is not usable")
        found: List[CarProfile] = []
        seen = set()
        repaired = False
        for item in raw["profiles"]:
            profile, fixed = _parse_profile(item)
            repaired = repaired or fixed
            if profile is None or profile.id in seen:
                repaired = True
                continue
            seen.add(profile.id)
            found.append(profile)
        if not found:
            raise ValueError("car profile file has no profiles")
        active = raw.get("active")
        if not isinstance(active, str) or active not in seen:
            active = found[0].id
            repaired = True
        self.profiles = found
        self.active_id = active
        if repaired:
            self.save()

    def save(self) -> None:
        data = {
            "active": self.active_id,
            "profiles": [
                {
                    "id": profile.id,
                    "name": profile.name,
                    "channels": [{"name": ch.name, "role": ch.role, "location": ch.location}
                                 for ch in profile.channels],
                    "eq_links": list(profile.eq_links),
                    "inputs": list(profile.inputs),
                }
                for profile in self.profiles
            ],
        }
        folder = os.path.dirname(self.path) or "."
        tmp = os.path.join(folder, f".{os.path.basename(self.path)}.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, self.path)

    def active(self) -> CarProfile:
        for profile in self.profiles:
            if profile.id == self.active_id:
                return profile
        self.active_id = self.profiles[0].id
        return self.profiles[0]

    def select(self, profile_id: str) -> None:
        if profile_id == self.active_id:
            return
        if profile_id not in {profile.id for profile in self.profiles}:
            raise ValueError(f"unknown car profile {profile_id}")
        self.active_id = profile_id
        self.save()

    def name_taken(self, name: str, except_id: str = "") -> bool:
        cleaned = clean_profile_name(name)
        return any(profile.name == cleaned and profile.id != except_id for profile in self.profiles)

    def create(self, name: str) -> CarProfile:
        cleaned = clean_profile_name(name)
        if not cleaned:
            raise ValueError("car profile needs a name")
        if self.name_taken(cleaned):
            raise ValueError("a car profile with that name already exists")
        profile = CarProfile(_new_id(), cleaned, default_channels())
        self.profiles.append(profile)
        self.active_id = profile.id
        self.save()
        return profile

    def rename(self, name: str) -> None:
        cleaned = clean_profile_name(name)
        if not cleaned:
            raise ValueError("car profile needs a name")
        if self.name_taken(cleaned, except_id=self.active_id):
            raise ValueError("a car profile with that name already exists")
        self.active().name = cleaned
        self.save()

    def delete_active(self) -> Optional[str]:
        """Drop the profile in use. Returns its name, or None when it is the only one."""
        if len(self.profiles) <= 1:
            return None
        index = next(i for i, profile in enumerate(self.profiles) if profile.id == self.active_id)
        removed = self.profiles.pop(index)
        self.active_id = self.profiles[min(index, len(self.profiles) - 1)].id
        self.save()
        return removed.name

    def set_input_name(self, index: int, name: str) -> str:
        """Remember what this car calls mixer input `index`. A blank name falls back to Input N."""
        defaults = default_input_names()
        if not 0 <= index < len(defaults):
            raise ValueError(index)
        cleaned = clean_channel_name(name, defaults[index])
        self.active().inputs[index] = cleaned
        self.save()
        return cleaned

    def set_eq_link(self, pair: int, linked: bool) -> None:
        """Remember whether EQ and crossover edits on channel pair 0..3 (CH1+2, …) write both channels."""
        if not 0 <= pair < EQ_PAIRS:
            raise ValueError(pair)
        self.active().eq_links[pair] = bool(linked)
        self.save()

    def apply_to(self, state) -> None:
        """Stamp this profile's names, types, and locations onto a DSP state. Audio is left alone."""
        for channel, layout in zip(state.channels, self.active().channels):
            channel.name = layout.name
            channel.role = layout.role
            channel.location = layout.location

    def capture(self, state) -> None:
        """Remember the names, types, and locations currently on screen. Audio is not stored."""
        layouts: List[ChannelLayout] = []
        defaults = list(zip(DEFAULT_NAMES, DEFAULT_ROLES, DEFAULT_LOCATIONS))
        for i, (fallback_name, fallback_role, fallback_loc) in enumerate(defaults):
            if i < len(state.channels):
                channel = state.channels[i]
                role = channel.role if channel.role in ROLES else fallback_role
                location = channel.location if channel.location in LOCATION_IDS else fallback_loc
                layouts.append(ChannelLayout(clean_channel_name(channel.name, fallback_name), role, location))
            else:
                layouts.append(ChannelLayout(fallback_name, fallback_role, fallback_loc))
        self.active().channels = layouts
        self.save()
