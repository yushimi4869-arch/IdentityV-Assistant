from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, ValidationInfo, field_validator


class _ConfigModel(BaseModel):
    model_config = ConfigDict(frozen=True)


NonEmptyString = Annotated[StrictStr, Field(min_length=1)]
PositiveFps = Annotated[StrictInt, Field(ge=1, le=120)]
PositiveInt = Annotated[StrictInt, Field(ge=1)]
UnitInterval = Annotated[float, Field(ge=0.0, le=1.0)]
HeartbeatInterval = Annotated[float, Field(ge=0.1, le=60.0)]
TaskTimeout = Annotated[StrictInt, Field(ge=30, le=900)]
DelayMilliseconds = Annotated[StrictInt, Field(ge=0, le=10_000)]
PositionJitter = Annotated[StrictInt, Field(ge=1, le=50)]
TimeJitter = Annotated[StrictInt, Field(ge=1, le=2_000)]


class WindowConfig(_ConfigModel):
    resolution: Literal["2560x1440", "1920x1080", "1600x900", "1280x720"] = "1600x900"
    position: Literal["center", "unrestricted", "top_left", "top_right", "bottom_left", "bottom_right"] = "top_right"
    borderless_layout: StrictBool = False
    always_on_top: StrictBool = True
    focus_game_on_start: StrictBool = True
    process_names: tuple[NonEmptyString, ...] = ("dwrg.exe", "IdentityV.exe")
    title_contains: tuple[NonEmptyString, ...] = ("第五人格", "Identity V")
    class_names: tuple[NonEmptyString, ...] = ()


class CaptureConfig(_ConfigModel):
    backend: Literal["auto", "wgc", "dxcam", "mss"] = "wgc"
    idle_fps: PositiveFps = 3
    active_fps: PositiveFps = 10


class OverlayConfig(_ConfigModel):
    mode: Literal["off", "sidebar", "corner"] = "sidebar"


class HotkeysConfig(_ConfigModel):
    """Shell-level global shortcuts; the engine never reads this section."""

    start: NonEmptyString = "Ctrl+Alt+J"
    stop: NonEmptyString = "Ctrl+Alt+K"


class VisionConfig(_ConfigModel):
    template_threshold: UnitInterval = 0.85
    state_confirmation_count: PositiveInt = 2

    @field_validator("template_threshold", mode="before")
    @classmethod
    def reject_non_numeric_threshold(cls, value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("template_threshold must be a number")
        return value


class AutomationConfig(_ConfigModel):
    login_platform: Literal["android", "ios"] = "android"
    login_timeout_seconds: TaskTimeout = 300
    screenshot_after_click_ms: DelayMilliseconds = 500
    click_after_detection_ms: DelayMilliseconds = 500
    click_position_jitter_px: PositionJitter = 14
    click_interval_jitter_ms: TimeJitter = 120
    click_duration_jitter_ms: TimeJitter = 15
    blackjack_infinite_loop: StrictBool = False
    hunter_match_infinite_loop: StrictBool = False
    hunter_rank_infinite_loop: StrictBool = False
    hide_seek_infinite_loop: StrictBool = False
    camera_turn_scale_percent: Annotated[StrictInt, Field(ge=20, le=300)] = 100


JournalStage = Literal["observe", "dry_run", "short", "limited", "normal"]


class JournalConfig(_ConfigModel):
    """Engine-side 加页手记 settings; recognition prefs live in the shell."""

    sec: float = 540.0
    loop: int = 1
    difficulty: Literal["S0", "S1"] = "S0"
    stage: JournalStage = "limited"
    live_snap: StrictBool = False
    foreground_wait_sec: float = 20.0
    foreground_wait_poll_sec: float = 0.5

    @field_validator("sec", mode="before")
    @classmethod
    def clamp_sec(cls, value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 540.0
        return max(0.5, min(3600.0, float(value)))

    @field_validator("loop", mode="before")
    @classmethod
    def clamp_loop(cls, value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, int):
            return 1
        return max(1, min(10, value))

    @field_validator("difficulty", mode="before")
    @classmethod
    def normalize_difficulty(cls, value: Any) -> Any:
        aliases = {
            "s0": "S0", "新手": "S0", "novice": "S0", "normal": "S0",
            "s1": "S1", "hard": "S1", "困难": "S1", "nightmare": "S1", "噩梦": "S1",
        }
        return aliases.get(str(value or "").strip().casefold(), "S0")

    @field_validator("stage", mode="before")
    @classmethod
    def normalize_stage(cls, value: Any) -> Any:
        text = str(value or "").strip()
        return text if text in ("observe", "dry_run", "short", "limited", "normal") else "limited"

    @field_validator("live_snap", mode="before")
    @classmethod
    def normalize_live_snap(cls, value: Any) -> Any:
        return value if isinstance(value, bool) else False

    @field_validator("foreground_wait_sec", mode="before")
    @classmethod
    def clamp_foreground_wait(cls, value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 20.0
        return max(0.0, min(120.0, float(value)))

    @field_validator("foreground_wait_poll_sec", mode="before")
    @classmethod
    def clamp_foreground_poll(cls, value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 0.5
        return max(0.05, min(2.0, float(value)))


class EngineConfig(_ConfigModel):
    memory_protection: StrictBool = False
    heartbeat_interval_seconds: HeartbeatInterval = 2.0
    window: WindowConfig = Field(default_factory=WindowConfig)
    capture: CaptureConfig = Field(default_factory=CaptureConfig)
    overlay: OverlayConfig = Field(default_factory=OverlayConfig)
    vision: VisionConfig = Field(default_factory=VisionConfig)
    automation: AutomationConfig = Field(default_factory=AutomationConfig)
    debug: dict[str, Any] = Field(default_factory=dict)
    journal: JournalConfig = Field(default_factory=JournalConfig)

    @field_validator("heartbeat_interval_seconds", mode="before")
    @classmethod
    def reject_non_numeric_intervals(cls, value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("interval must be a number")
        return value

    @field_validator("journal", mode="before")
    @classmethod
    def require_journal_object(cls, value: Any) -> Any:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("journal must be an object")
        return value

    @field_validator("debug", mode="before")
    @classmethod
    def require_debug_object(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            raise ValueError("debug must be an object")
        if "save_failure_screenshots" in value and not isinstance(value["save_failure_screenshots"], bool):
            raise ValueError("save_failure_screenshots must be boolean")
        return value
