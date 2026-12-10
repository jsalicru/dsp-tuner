"""Car profiles: channel names, types, and locations saved on this computer."""
import json

import pytest

from dsptuner.device import DEFAULT_LOCATIONS, DEFAULT_NAMES, DEFAULT_ROLES, DspState
from dsptuner.profiles import FILENAME, ProfileStore


def test_eq_links_default_off_and_round_trip(tmp_path):
    store = ProfileStore.open(tmp_path)
    assert store.active().eq_links == [False, False, False, False]
    store.set_eq_link(0, True)
    store.set_eq_link(2, True)
    again = ProfileStore.open(tmp_path)
    assert again.active().eq_links == [True, False, True, False]
    raw = json.loads((tmp_path / FILENAME).read_text())
    del raw["profiles"][0]["eq_links"]
    (tmp_path / FILENAME).write_text(json.dumps(raw), encoding="utf-8")
    repaired = ProfileStore.open(tmp_path)
    assert repaired.active().eq_links == [False, False, False, False]
    assert repaired.active().channels[0].name == "Dash L"


def test_input_names_round_trip_and_repair(tmp_path):
    store = ProfileStore.open(tmp_path)
    assert store.active().inputs == [f"Input {i}" for i in range(1, 7)]
    assert store.set_input_name(0, "  Front RCA  ") == "Front RCA"
    assert store.set_input_name(2, "") == "Input 3"
    again = ProfileStore.open(tmp_path)
    assert again.active().inputs[0] == "Front RCA"
    assert again.active().inputs[2] == "Input 3"
    truck = again.create("Truck")
    assert truck.inputs == [f"Input {i}" for i in range(1, 7)]
    again.select(again.profiles[0].id)
    assert again.active().inputs[0] == "Front RCA"
    raw = json.loads((tmp_path / FILENAME).read_text())
    del raw["profiles"][0]["inputs"]
    (tmp_path / FILENAME).write_text(json.dumps(raw), encoding="utf-8")
    repaired = ProfileStore.open(tmp_path)
    assert repaired.active().inputs == [f"Input {i}" for i in range(1, 7)]
    assert repaired.active().channels[0].name == "Dash L"


def test_fresh_store_seeds_my_car(tmp_path):
    store = ProfileStore.open(tmp_path)
    profile = store.active()
    assert profile.name == "My car"
    assert [(c.name, c.role, c.location) for c in profile.channels] == list(
        zip(DEFAULT_NAMES, DEFAULT_ROLES, DEFAULT_LOCATIONS))
    assert (tmp_path / FILENAME).is_file()
    again = ProfileStore.open(tmp_path)
    assert again.active().id == profile.id
    assert not again.replaced_unreadable


def test_profiles_stay_independent_of_each_other_and_of_audio(tmp_path):
    store = ProfileStore.open(tmp_path)
    mine = store.active().id
    truck = store.create("Truck")
    state = DspState()
    state.channels[0].level_db = -6.0
    state.channels[0].hp_freq = 80
    state.channels[0].name = "Left horn"
    state.channels[0].role = "tweeter"
    state.channels[0].location = "rear-deck-l"
    store.capture(state)

    raw = json.loads((tmp_path / FILENAME).read_text())
    saved = next(p for p in raw["profiles"] if p["id"] == truck.id)
    assert saved["channels"][0] == {"name": "Left horn", "role": "tweeter", "location": "rear-deck-l"}
    assert "level_db" not in saved["channels"][0]

    store.select(mine)
    store.apply_to(state)
    assert state.channels[0].name == "Dash L"
    assert state.channels[0].location == "dash-l"
    assert state.channels[0].level_db == -6.0
    assert state.channels[0].hp_freq == 80

    store.select(truck.id)
    store.apply_to(state)
    assert state.channels[0].name == "Left horn"
    assert state.channels[0].role == "tweeter"
    assert state.channels[0].location == "rear-deck-l"
    assert state.channels[0].level_db == -6.0
    assert ProfileStore.open(tmp_path).active().name == "Truck"


def test_cannot_delete_the_only_profile(tmp_path):
    store = ProfileStore.open(tmp_path)
    assert store.delete_active() is None
    assert [p.name for p in store.profiles] == ["My car"]


def test_delete_selects_a_remaining_profile(tmp_path):
    store = ProfileStore.open(tmp_path)
    store.create("Truck")
    store.create("Wagon")
    assert store.delete_active() == "Wagon"
    assert store.active().name == "Truck"
    assert [p.name for p in ProfileStore.open(tmp_path).profiles] == ["My car", "Truck"]


def test_duplicate_and_blank_names_are_refused(tmp_path):
    store = ProfileStore.open(tmp_path)
    with pytest.raises(ValueError):
        store.create("  My   car ")
    with pytest.raises(ValueError):
        store.create("   ")
    store.create("Truck")
    with pytest.raises(ValueError):
        store.rename("My car")
    store.rename("  Work   truck ")
    assert store.active().name == "Work truck"


def test_unreadable_file_is_replaced(tmp_path):
    (tmp_path / FILENAME).write_text("{not json", encoding="utf-8")
    store = ProfileStore.open(tmp_path)
    assert store.replaced_unreadable
    assert store.active().name == "My car"
    again = ProfileStore.open(tmp_path)
    assert not again.replaced_unreadable
    assert again.active().id == store.active().id


def test_stock_names_are_the_location_labels(tmp_path):
    store = ProfileStore.open(tmp_path)
    assert [c.name for c in store.active().channels] == [
        "Dash L", "Dash R", "Front door L", "Front door R",
        "Front door L 2", "Front door R 2", "Trunk L", "Trunk R",
    ]


def test_legacy_stock_names_follow_the_location(tmp_path):
    store = ProfileStore.open(tmp_path)
    raw = json.loads((tmp_path / FILENAME).read_text())
    legacy = ["Front L tweeter", "Front R tweeter", "Front L mid", "Front R mid",
              "Front L woofer", "Front R woofer", "Sub 1", "Sub 2"]
    for channel, name in zip(raw["profiles"][0]["channels"], legacy):
        channel["name"] = name
    raw["profiles"][0]["channels"][0]["name"] = "Morel in the kick"
    raw["profiles"][0]["channels"][1]["location"] = "dash-c"
    (tmp_path / FILENAME).write_text(json.dumps(raw), encoding="utf-8")
    again = ProfileStore.open(tmp_path)
    names = [c.name for c in again.active().channels]
    assert names[0] == "Morel in the kick"
    assert names[1] == "Front R tweeter"
    assert names[2:] == ["Front door L", "Front door R", "Front door L 2", "Front door R 2", "Trunk L", "Trunk R"]


def test_broken_channel_falls_back_to_the_builtin_layout(tmp_path):
    store = ProfileStore.open(tmp_path)
    pid = store.active().id
    raw = json.loads((tmp_path / FILENAME).read_text())
    raw["profiles"][0]["channels"][0]["role"] = "banana"
    raw["profiles"][0]["channels"][0]["name"] = "  Door   left  "
    raw["active"] = "missing"
    (tmp_path / FILENAME).write_text(json.dumps(raw), encoding="utf-8")
    again = ProfileStore.open(tmp_path)
    assert again.active().id == pid
    assert again.active().channels[0].name == "Door left"
    assert again.active().channels[0].role == "tweeter"
