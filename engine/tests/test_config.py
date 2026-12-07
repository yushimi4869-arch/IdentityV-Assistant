import json
from pathlib import Path

import pytest

from config.loader import parse_config, parse_hotkeys
from config.schema import EngineConfig, HotkeysConfig
from tasks.journal_task import JournalSettings


def test_config_accepts_default_shape() -> None:
    config = parse_config({"engine": {"memory_protection": False}, "game_window": {"process_names": ["game.exe"], "title_contains": ["Game"]}})
    assert config.window.process_names == ("game.exe",)
    assert config.capture.backend == "wgc"
    assert config.memory_protection is False
    assert config.automation.login_platform == "android"
    assert config.automation.login_timeout_seconds == 300
    assert config.automation.screenshot_after_click_ms == 500


def test_config_rejects_bad_threshold() -> None:
    with pytest.raises(ValueError, match="template_threshold"):
        parse_config({"vision": {"template_threshold": 2}})


def test_config_rejects_non_positive_capture_rate() -> None:
    with pytest.raises(ValueError, match="capture.idle_fps"):
        parse_config({"capture": {"idle_fps": 0}})


def test_config_requires_nonzero_click_randomness() -> None:
    with pytest.raises(ValueError, match="click_position_jitter_px"):
        parse_config({"automation": {"click_position_jitter_px": 0}})


def test_config_models_are_frozen_and_validate_direct_construction() -> None:
    config = EngineConfig(capture={"idle_fps": 5})
    assert config.capture.idle_fps == 5
    with pytest.raises(ValueError):
        EngineConfig(capture={"idle_fps": True})


def test_default_config_pins_journal_defaults() -> None:
    path = Path(__file__).resolve().parents[2] / "config" / "default.json"
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    assert data["journal"] == {
        "sec": 540, "loop": 1, "difficulty": "S0", "stage": "limited", "live_snap": False,
        "foreground_wait_sec": 20.0, "foreground_wait_poll_sec": 0.5,
    }
    assert JournalSettings.from_config(parse_config(data)) == JournalSettings()


def test_foreground_start_and_wait_defaults_are_explicit() -> None:
    path = Path(__file__).resolve().parents[2] / "config" / "default.json"
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    assert data["game_window"]["focus_game_on_start"] is True
    assert EngineConfig().window.focus_game_on_start is True
    assert parse_config(data).window.focus_game_on_start is True
    assert parse_config({}).window.focus_game_on_start is True
    assert parse_config(
        {"game_window": {"focus_game_on_start": False}}
    ).window.focus_game_on_start is False
    with pytest.raises(ValueError):
        parse_config({"game_window": {"focus_game_on_start": "yes"}})

    assert JournalSettings().foreground_wait_sec == 20.0
    assert JournalSettings().foreground_wait_poll_sec == 0.5
    assert parse_config(data).journal.foreground_wait_sec == 20.0
    assert parse_config(
        {"journal": {"foreground_wait_sec": 0}}
    ).journal.foreground_wait_sec == 0.0
    assert parse_config(
        {"journal": {"foreground_wait_poll_sec": 0.05}}
    ).journal.foreground_wait_poll_sec == 0.05
    assert parse_config(
        {"journal": {"foreground_wait_sec": "soon"}}
    ).journal.foreground_wait_sec == 20.0


def test_borderless_layout_defaults_to_false_and_parses_the_opt_in() -> None:
    path = Path(__file__).resolve().parents[2] / "config" / "default.json"
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    assert data["game_window"]["borderless_layout"] is False
    assert EngineConfig().window.borderless_layout is False
    assert parse_config(data).window.borderless_layout is False
    assert parse_config({}).window.borderless_layout is False
    assert parse_config({"game_window": {"borderless_layout": True}}).window.borderless_layout is True
    with pytest.raises(ValueError):
        parse_config({"game_window": {"borderless_layout": "yes"}})


def test_always_on_top_defaults_to_true_and_parses_the_opt_out() -> None:
    path = Path(__file__).resolve().parents[2] / "config" / "default.json"
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    assert data["game_window"]["always_on_top"] is True
    assert EngineConfig().window.always_on_top is True
    assert parse_config(data).window.always_on_top is True
    assert parse_config({}).window.always_on_top is True
    assert parse_config({"game_window": {"always_on_top": False}}).window.always_on_top is False
    with pytest.raises(ValueError):
        parse_config({"game_window": {"always_on_top": "no"}})


def test_default_config_pins_global_hotkey_defaults() -> None:
    path = Path(__file__).resolve().parents[2] / "config" / "default.json"
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    assert data["hotkeys"] == {
        "start": "Ctrl+Alt+J",
        "stop": "Ctrl+Alt+K",
        "overlay_toggle": "Ctrl+Alt+O",
        "overlay_toggle_enabled": True,
    }
    assert HotkeysConfig().start == "Ctrl+Alt+J"
    assert HotkeysConfig().stop == "Ctrl+Alt+K"
    assert parse_hotkeys({}).start == "Ctrl+Alt+J"
    assert parse_hotkeys(data).stop == "Ctrl+Alt+K"
    assert parse_hotkeys({"hotkeys": {"start": "Ctrl+Shift+J"}}).start == "Ctrl+Shift+J"
    with pytest.raises(ValueError):
        parse_hotkeys({"hotkeys": {"start": ""}})


def test_overlay_defaults_to_sidebar_and_parses_all_modes() -> None:
    path = Path(__file__).resolve().parents[2] / "config" / "default.json"
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    assert data["overlay"] == {
        "mode": "sidebar",
        "always_on_top": True,
        "reassert_sec": 1.0,
        "interactive": False,
    }
    assert EngineConfig().overlay.mode == "sidebar"
    assert parse_config({}).overlay.mode == "sidebar"
    assert parse_config(data).overlay.mode == "sidebar"
    assert parse_config({"overlay": {"mode": "corner"}}).overlay.mode == "corner"
    assert parse_config({"overlay": {"mode": "off"}}).overlay.mode == "off"
    with pytest.raises(ValueError, match="overlay.mode"):
        parse_config({"overlay": {"mode": "window"}})
