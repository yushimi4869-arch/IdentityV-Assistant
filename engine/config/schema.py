from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, ValidationInfo, field_validator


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
    resolution: Literal["auto", "2560x1440", "1920x1080", "1600x900", "1280x720"] = "1600x900"
    position: Literal["center", "unrestricted", "top_left", "top_right", "bottom_left", "bottom_right"] = "top_right"
    borderless_layout: StrictBool = False
    always_on_top: StrictBool = True
    focus_game_on_start: StrictBool = True
    focus_restore_own_windows: StrictBool = True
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


class LoginRoutineConfig(_ConfigModel):
    """Post-login chores. Paid purchases are never confirmed by the engine."""

    enabled: StrictBool = True
    share_reward: StrictBool = False
    share_use_makeup_card: StrictBool = False
    share_weekly_share_enabled: StrictBool = True
    daily_reward: StrictBool = False
    guild_checkin: StrictBool = False
    store_special: StrictBool = True
    store_allow_purchase: StrictBool = False
    battle_stats: StrictBool = True
    battle_stats_after_matches: StrictBool = True
    battle_stats_min_matches: Annotated[StrictInt, Field(ge=1, le=10)] = 3
    step_timeout_sec: Annotated[StrictInt, Field(ge=5, le=120)] = 20
    share_reward_status_verify_enabled: StrictBool = True
    share_reward_mail_retry_max: Annotated[StrictInt, Field(ge=1, le=5)] = 2


class AutomationConfig(_ConfigModel):
    login_platform: Literal["android", "ios"] = "android"
    login_timeout_seconds: TaskTimeout = 300
    # ★ 2026-12-19 b41（D006 可回退）：登录超时自愈。
    #   12-18 夜登录阶段 600s 零识别（游戏停在网络错误/维护页）直接 TIMEOUT 闲置 2 小时。
    #   ① 阶段识别为 None 持续 `login_stuck_recover_after_sec` 后，每
    #      `login_stuck_recover_interval_sec` 按 OCR 点击「重试/重新连接/确定」并记日志；
    #   ② 整段超时后按 ESC 关弹窗、换新 deadline 重试，最多 `login_timeout_retry_max` 次。
    login_stuck_recover_enabled: StrictBool = True
    login_stuck_recover_after_sec: Annotated[StrictFloat, Field(ge=5, le=300)] = 30.0
    login_stuck_recover_interval_sec: Annotated[StrictFloat, Field(ge=5, le=300)] = 20.0
    login_stuck_recover_max: Annotated[StrictInt, Field(ge=1, le=20)] = 8
    login_timeout_retry_max: Annotated[StrictInt, Field(ge=0, le=5)] = 2
    login_game_update_wait_enabled: StrictBool = True
    login_game_update_timeout_seconds: Annotated[StrictInt, Field(ge=60, le=7200)] = 2400
    login_account_uuid: StrictStr = ""
    login_account_name: StrictStr = ""
    login_routine: LoginRoutineConfig = Field(default_factory=LoginRoutineConfig)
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
    # D006: fall back to the in-match HUD clock when the bottom-left icon
    # template is hidden by an overlay, so `playing` is not stuck on loading.
    hunter_in_match_clock_enabled: StrictBool = True
    hunter_in_match_clock_interval_sec: Annotated[StrictFloat, Field(gt=0, le=10)] = 1.5
    # D006: ModeEntry backs out to the lobby once when the first probe lands on
    # an unknown screen (rank season page, mail page) before giving up.
    mode_entry_return_home_enabled: StrictBool = True
    mode_entry_return_home_esc_max: Annotated[StrictInt, Field(ge=0, le=5)] = 3


JournalStage = Literal["observe", "dry_run", "short", "limited", "normal"]
JournalMap = Literal["doom_daughter", "phosphorescence"]
JournalMapDifficulty = Literal["novice", "easy", "normal", "hard", "nightmare"]
JournalRole = Literal["sage", "protagonist", "messenger", "hero", "protector"]

_UNLOCKED_JOURNAL_MAPS = frozenset({"doom_daughter"})
_UNLOCKED_JOURNAL_DIFFICULTIES = frozenset({"novice"})
_UNLOCKED_JOURNAL_ROLES = frozenset({"messenger"})
DEFAULT_LOADOUT_ITEMS: tuple[str, ...] = ("被遗忘的信仰", "谎言之眼")

_MOUSE_RUN_KEYS = frozenset({"mouse_x1", "mouse_x2", "mouse_middle", "mouse_right"})
_RUN_KEY_ALIASES: dict[str, str] = {
    "lshift": "shift", "shift": "shift", "rshift": "shift",
    "right": "mouse_right", "mouse_right": "mouse_right", "right_click": "mouse_right", "rmb": "mouse_right",
    "middle": "mouse_middle", "mouse_middle": "mouse_middle", "middle_click": "mouse_middle", "mmb": "mouse_middle",
    "x1": "mouse_x1", "mouse_x1": "mouse_x1", "mouse4": "mouse_x1", "xbutton1": "mouse_x1",
    "x2": "mouse_x2", "mouse_x2": "mouse_x2", "mouse5": "mouse_x2", "xbutton2": "mouse_x2",
    "control": "ctrl", "ctrl": "ctrl", "lctrl": "ctrl", "rctrl": "ctrl",
    "lalt": "alt", "ralt": "alt", "alt": "alt",
    "caps_lock": "capslock", "capslock": "capslock",
    "escape": "esc", "esc": "esc",
    "return": "enter", "enter": "enter",
    "~": "`", "`": "`",
}
_SEND_INPUT_RUN_KEYS = (
    frozenset({
        "backspace", ";", "ctrl", "capslock", "]", "space", "shift", "/", "=",
        "tab", "`", "\\", "esc", ",", "alt", "[", "enter", "'", ".", "-",
    })
    | frozenset("abcdefghijklmnopqrstuvwxyz0123456789")
    | frozenset(f"f{i}" for i in range(1, 13))
)


JOURNAL_MAP_LABELS_ZH: dict[str, str] = {
    "doom_daughter": "厄运之女",
    "phosphorescence": "磷光症",
}
JOURNAL_DIFFICULTY_LABELS_ZH: dict[str, str] = {
    "novice": "新手",
    "easy": "简单",
    "normal": "普通",
    "hard": "困难",
    "nightmare": "噩梦",
}
JOURNAL_ROLE_LABELS_ZH: dict[str, str] = {
    "sage": "智者",
    "protagonist": "主角",
    "messenger": "信使",
    "hero": "英雄",
    "protector": "庇佑者",
}


def normalize_journal_map(value: Any) -> str:
    aliases = {
        "厄运之女": "doom_daughter", "doom_daughter": "doom_daughter",
        "磷光症": "phosphorescence", "phosphorescence": "phosphorescence",
    }
    mapped = aliases.get(str(value or "").strip().casefold(), "")
    return mapped if mapped in _UNLOCKED_JOURNAL_MAPS else "doom_daughter"


def normalize_map_difficulty(value: Any) -> str:
    aliases = {
        "新手": "novice", "novice": "novice",
        "简单": "easy", "easy": "easy",
        "普通": "normal", "normal": "normal",
        "困难": "hard", "hard": "hard",
        "噩梦": "nightmare", "nightmare": "nightmare",
    }
    mapped = aliases.get(str(value or "").strip().casefold(), "")
    return mapped if mapped in _UNLOCKED_JOURNAL_DIFFICULTIES else "novice"


def normalize_journal_role(value: Any) -> str:
    aliases = {
        "信使": "messenger", "messenger": "messenger",
        "智者": "sage", "sage": "sage",
        "主角": "protagonist", "protagonist": "protagonist",
        "英雄": "hero", "hero": "hero",
        "庇佑者": "protector", "protector": "protector",
    }
    key = str(value or "").strip().casefold()
    mapped = aliases.get(key, key)
    return mapped if mapped in _UNLOCKED_JOURNAL_ROLES else "messenger"


def normalize_run_key(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return "shift"
    key = str(value).strip().casefold()
    key = _RUN_KEY_ALIASES.get(key, key)
    if key in _MOUSE_RUN_KEYS or key in _SEND_INPUT_RUN_KEYS:
        return key
    return "shift"


def normalize_loadout_items(value: Any) -> list[str]:
    _ = value
    return list(DEFAULT_LOADOUT_ITEMS)


CHAPTER_SELL_QUALITIES: tuple[str, ...] = ("unique", "rare", "epic", "mythic")
DEFAULT_CHAPTER_SELL_QUALITIES: tuple[str, ...] = ("unique",)
_CHAPTER_SELL_INTERVAL_ALIASES: dict[str, str] = {
    "every": "every", "每局": "every", "per_round": "every",
    "every_n": "every_n", "n": "every_n", "每n局": "every_n", "每_n局": "every_n",
}


def normalize_chapter_sell_interval(value: Any) -> str:
    key = str(value or "").strip().casefold()
    return _CHAPTER_SELL_INTERVAL_ALIASES.get(key, "every_n")


def normalize_chapter_sell_every_n(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 5
    return max(2, min(100, int(value)))


def normalize_chapter_sell_qualities(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return list(DEFAULT_CHAPTER_SELL_QUALITIES)
    out: list[str] = []
    for item in value:
        q = str(item or "").strip().casefold()
        if q in CHAPTER_SELL_QUALITIES and q not in out:
            out.append(q)
    return out or list(DEFAULT_CHAPTER_SELL_QUALITIES)


class JournalConfig(_ConfigModel):
    """Engine-side 加页手记 settings; recognition prefs live in the shell."""

    sec: float = 0.0
    loop: int = 1
    difficulty: Literal["S0", "S1"] = "S0"
    map: JournalMap = "doom_daughter"
    map_difficulty: JournalMapDifficulty = "novice"
    role: JournalRole = "messenger"
    run_key: str = "shift"
    loadout_items: list[str] = Field(default_factory=lambda: list(DEFAULT_LOADOUT_ITEMS))
    stage: JournalStage = "limited"
    live_snap: StrictBool = False
    foreground_wait_sec: float = 20.0
    foreground_wait_poll_sec: float = 0.5
    chapter_sell_enabled: StrictBool = False
    chapter_sell_interval: Literal["every", "every_n"] = "every_n"
    chapter_sell_every_n: Annotated[StrictInt, Field(ge=2, le=100)] = 5
    chapter_sell_qualities: list[str] = Field(default_factory=lambda: list(DEFAULT_CHAPTER_SELL_QUALITIES))
    chapter_sell_confirm_dialog_probe_enabled: StrictBool = False
    chapter_sell_move_empty_guard_enabled: StrictBool = True
    disconnect_guard_enabled: StrictBool = True
    disconnect_check_interval_sec: float = 20.0
    disconnect_max_reconnects: Annotated[StrictInt, Field(ge=0, le=10)] = 3
    # ★ 2026-12-19 b41（D006 可回退）：轮间领取「今日前三场战斗」奖励。
    #   旧行为只在整轮任务 COMPLETED 时领（loop=150 永不触发）；开启后每局
    #   Settle 回大厅即检查 rounds_today ≥ 门槛并领一次，最多尝试 2 局。
    battle_claim_midrun_enabled: StrictBool = True
    battle_claim_midrun_min_matches: Annotated[StrictInt, Field(ge=0, le=30)] = 0
    # ★ 2026-12-26 b65（D006 可回退）：跨午夜会话局数计数修复。
    cross_midnight_cycle_fix_enabled: StrictBool = True
    # ★ 2026-12-29 b74（D006 可回退）：跨零点自动重置 3 局对局领奖与重检加页手记签到/每日任务。
    cross_midnight_daily_refresh_enabled: StrictBool = True
    # ★ 2026-12-28 b68（D006 可回退）：开局前与每局轮间检测并切换地图/难度/职业。
    lobby_preset_check_enabled: StrictBool = True
    # ★ 2026-12-28 b68（D006 可回退）：达到推理之径本周积分上限（如 42000/42000）后自动停止。
    weekly_cap_stop_enabled: StrictBool = False
    weekly_cap_check_every_n: Annotated[StrictInt, Field(ge=1, le=20)] = 5
    # ★ 2026-12-21：加页手记大厅「活动 → 每日签到」确定性流程（大厅右侧活动→左栏每日签到→
    #   日历今日格子→确认记录），默认开启；置 False 即回退为完全不签到（D006）。
    journal_checkin: StrictBool = True
    journal_rewards: StrictBool = False
    # ★ 2026-12-29 b76（D006 可回退）：撤离最后 60s 未回准备房提交时用夜莺 Y 键保底提交。
    nightingale_emergency_enabled: StrictBool = True

    @field_validator("sec", mode="before")
    @classmethod
    def clamp_sec(cls, value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 0.0
        v = float(value)
        return 0.0 if v <= 0 else max(0.5, min(3600.0, v))

    @field_validator("loop", mode="before")
    @classmethod
    def clamp_loop(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 1
        return max(0, int(value))

    @field_validator("difficulty", mode="before")
    @classmethod
    def normalize_difficulty(cls, value: Any) -> str:
        k = str(value or "").strip().casefold()
        if k in ("s1", "hard", "困难", "nightmare", "噩梦"):
            return "S1"
        return "S0"

    @field_validator("map", mode="before")
    @classmethod
    def normalize_map(cls, value: Any) -> str:
        return normalize_journal_map(value)

    @field_validator("map_difficulty", mode="before")
    @classmethod
    def normalize_map_difficulty(cls, value: Any) -> str:
        return normalize_map_difficulty(value)

    @field_validator("role", mode="before")
    @classmethod
    def normalize_role(cls, value: Any) -> str:
        return normalize_journal_role(value)

    @field_validator("run_key", mode="before")
    @classmethod
    def normalize_key(cls, value: Any) -> str:
        return normalize_run_key(value)

    @field_validator("loadout_items", mode="before")
    @classmethod
    def normalize_loadout(cls, value: Any) -> list[str]:
        return normalize_loadout_items(value)

    @field_validator("stage", mode="before")
    @classmethod
    def normalize_stage(cls, value: Any) -> str:
        s = str(value or "").strip()
        return s if s in ("observe", "dry_run", "short", "limited", "normal") else "limited"

    @field_validator("live_snap", mode="before")
    @classmethod
    def normalize_live_snap(cls, value: Any) -> bool:
        return value if isinstance(value, bool) else False

    @field_validator("foreground_wait_sec", mode="before")
    @classmethod
    def clamp_foreground_wait(cls, value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 20.0
        return max(0.0, min(120.0, float(value)))

    @field_validator("foreground_wait_poll_sec", mode="before")
    @classmethod
    def clamp_foreground_poll(cls, value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 0.5
        return max(0.05, min(2.0, float(value)))

    @field_validator("chapter_sell_interval", mode="before")
    @classmethod
    def normalize_sell_interval(cls, value: Any) -> str:
        return normalize_chapter_sell_interval(value)

    @field_validator("chapter_sell_every_n", mode="before")
    @classmethod
    def clamp_sell_every_n(cls, value: Any) -> int:
        return normalize_chapter_sell_every_n(value)

    @field_validator("chapter_sell_qualities", mode="before")
    @classmethod
    def normalize_sell_qualities(cls, value: Any) -> list[str]:
        return normalize_chapter_sell_qualities(value)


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
        if isinstance(value, JournalConfig):
            return value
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
