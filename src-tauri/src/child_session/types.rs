use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

pub const CHILD_SESSION_WIDTH: i32 = 1920;
pub const CHILD_SESSION_HEIGHT: i32 = 1080;

pub const ARG_CHILD_SESSION_HOST: &str = "--child-session-host";
pub const ARG_IN_CHILD_SESSION: &str = "--in-child-session";
pub const ARG_AUTO_LAUNCH_GAME: &str = "--auto-launch-game";
pub const ARG_AUTO_START_JOURNAL: &str = "--auto-start-journal";
pub const ARG_AUTO_START_QUEUE: &str = "--auto-start-queue";
pub const ARG_START_MUTED: &str = "--start-muted";
pub const ARG_START_UNMUTED: &str = "--start-unmuted";
pub const ARG_DEFAULT_INPUT_LOCKED: &str = "--default-input-locked";
pub const ARG_DEFAULT_INPUT_UNLOCKED: &str = "--default-input-unlocked";

pub const AUTO_START_OFF: &str = "off";
pub const AUTO_START_JOURNAL: &str = "journal";
pub const AUTO_START_QUEUE: &str = "queue";

pub fn normalize_auto_start_mode(raw: Option<&str>, legacy_journal: bool) -> String {
    match raw {
        Some(AUTO_START_OFF) => AUTO_START_OFF.into(),
        Some(AUTO_START_JOURNAL) => AUTO_START_JOURNAL.into(),
        Some(AUTO_START_QUEUE) => AUTO_START_QUEUE.into(),
        _ => {
            if legacy_journal {
                AUTO_START_JOURNAL.into()
            } else {
                AUTO_START_OFF.into()
            }
        }
    }
}

fn default_auto_start_mode() -> String {
    AUTO_START_OFF.into()
}

fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ChildSessionSettings {
    pub auto_launch_game: bool,
    pub auto_start_journal: bool,
    #[serde(default = "default_auto_start_mode")]
    pub auto_start_mode: String,
    pub start_muted: bool,
    /// Lock host keyboard/mouse forwarding to the child RDP window by default on start.
    #[serde(default = "default_true")]
    pub default_input_locked: bool,
    /// Suppress MuMu GameViewer inside the child session only. The main desktop's
    /// GameViewer / HKCU Run entry is left untouched. Default on; set false to keep it.
    #[serde(default = "default_true")]
    pub suppress_gameviewer: bool,
    /// Opt-in fallback: launch the child-session IVA through WTS + CreateProcessAsUser
    /// instead of the scheduled-task path. Default is off; see `session_launch.rs`.
    #[serde(default)]
    pub launch_via_wts: bool,
}

impl Default for ChildSessionSettings {
    fn default() -> Self {
        Self {
            auto_launch_game: false,
            auto_start_journal: false,
            auto_start_mode: AUTO_START_OFF.into(),
            start_muted: true,
            default_input_locked: true,
            suppress_gameviewer: true,
            launch_via_wts: false,
        }
    }
}

pub fn migrate(settings: &mut Value) {
    let Some(root) = settings.as_object_mut() else {
        return;
    };
    let section = root.entry("child_session").or_insert_with(|| json!({}));
    if !section.is_object() {
        *section = json!({});
    }
    let defaults = ChildSessionSettings::default();
    if !section
        .get("auto_launch_game")
        .is_some_and(Value::is_boolean)
    {
        section["auto_launch_game"] = json!(defaults.auto_launch_game);
    }
    if !section
        .get("auto_start_journal")
        .is_some_and(Value::is_boolean)
    {
        section["auto_start_journal"] = json!(defaults.auto_start_journal);
    }
    let legacy_journal = section
        .get("auto_start_journal")
        .and_then(Value::as_bool)
        .unwrap_or(defaults.auto_start_journal);
    let raw_mode = section.get("auto_start_mode").and_then(Value::as_str);
    let mode = normalize_auto_start_mode(raw_mode, legacy_journal);
    section["auto_start_mode"] = json!(mode);
    section["auto_start_journal"] = json!(mode != AUTO_START_OFF);
    if !section.get("start_muted").is_some_and(Value::is_boolean) {
        section["start_muted"] = json!(defaults.start_muted);
    }
    if !section
        .get("default_input_locked")
        .is_some_and(Value::is_boolean)
    {
        section["default_input_locked"] = json!(defaults.default_input_locked);
    }
    if !section
        .get("suppress_gameviewer")
        .is_some_and(Value::is_boolean)
    {
        section["suppress_gameviewer"] = json!(defaults.suppress_gameviewer);
    }
    if !section.get("launch_via_wts").is_some_and(Value::is_boolean) {
        section["launch_via_wts"] = json!(defaults.launch_via_wts);
    }
}

pub fn settings_from_value(settings: &Value) -> ChildSessionSettings {
    let defaults = ChildSessionSettings::default();
    let Some(section) = settings.get("child_session").and_then(Value::as_object) else {
        return defaults;
    };
    let legacy_journal = section
        .get("auto_start_journal")
        .and_then(Value::as_bool)
        .unwrap_or(defaults.auto_start_journal);
    let auto_start_mode = normalize_auto_start_mode(
        section.get("auto_start_mode").and_then(Value::as_str),
        legacy_journal,
    );
    ChildSessionSettings {
        auto_launch_game: section
            .get("auto_launch_game")
            .and_then(Value::as_bool)
            .unwrap_or(defaults.auto_launch_game),
        auto_start_journal: auto_start_mode != AUTO_START_OFF,
        auto_start_mode,
        start_muted: section
            .get("start_muted")
            .and_then(Value::as_bool)
            .unwrap_or(defaults.start_muted),
        default_input_locked: section
            .get("default_input_locked")
            .and_then(Value::as_bool)
            .unwrap_or(defaults.default_input_locked),
        suppress_gameviewer: section
            .get("suppress_gameviewer")
            .and_then(Value::as_bool)
            .unwrap_or(defaults.suppress_gameviewer),
        launch_via_wts: section
            .get("launch_via_wts")
            .and_then(Value::as_bool)
            .unwrap_or(defaults.launch_via_wts),
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct EnvCheckItem {
    pub id: String,
    pub label_zh: String,
    pub label_en: String,
    pub status: String,
    pub detail_zh: String,
    pub detail_en: String,
    pub fixable: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ChildSessionEnvReport {
    pub ready: bool,
    pub can_auto_fix: bool,
    pub in_child_session: bool,
    pub current_session_id: u32,
    pub items: Vec<EnvCheckItem>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ChildSessionHostState {
    pub phase: String,
    pub host_pid: Option<u32>,
    pub host_hwnd: Option<isize>,
    pub session_id: Option<u32>,
    pub hidden: bool,
    pub muted: bool,
    #[serde(default)]
    pub input_locked: bool,
    pub auto_launch_game: bool,
    pub auto_start_journal: bool,
    #[serde(default = "default_auto_start_mode")]
    pub auto_start_mode: String,
    pub started_at: Option<String>,
    pub last_error: Option<String>,
}

impl Default for ChildSessionHostState {
    fn default() -> Self {
        Self {
            phase: "idle".into(),
            host_pid: None,
            host_hwnd: None,
            session_id: None,
            hidden: false,
            muted: true,
            input_locked: false,
            auto_launch_game: false,
            auto_start_journal: false,
            auto_start_mode: AUTO_START_OFF.into(),
            started_at: None,
            last_error: None,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct RuntimeSessionInfo {
    pub in_child_session: bool,
    pub session_id: u32,
    pub auto_launch_game: bool,
    pub auto_start_journal: bool,
    #[serde(default = "default_auto_start_mode")]
    pub auto_start_mode: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HostCliOptions {
    pub auto_launch_game: bool,
    pub auto_start_journal: bool,
    pub auto_start_mode: String,
    pub start_muted: bool,
    pub default_input_locked: bool,
    pub suppress_gameviewer: bool,
}

pub fn parse_host_cli_args<I, S>(args: I, defaults: &ChildSessionSettings) -> Option<HostCliOptions>
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let items: Vec<String> = args.into_iter().map(|s| s.as_ref().to_string()).collect();
    if !items.iter().any(|arg| arg == ARG_CHILD_SESSION_HOST) {
        return None;
    }
    let default_mode = normalize_auto_start_mode(
        Some(defaults.auto_start_mode.as_str()),
        defaults.auto_start_journal,
    );
    let mut opts = HostCliOptions {
        auto_launch_game: defaults.auto_launch_game,
        auto_start_journal: default_mode != AUTO_START_OFF,
        auto_start_mode: default_mode,
        start_muted: defaults.start_muted,
        default_input_locked: defaults.default_input_locked,
        suppress_gameviewer: defaults.suppress_gameviewer,
    };
    for arg in &items {
        match arg.as_str() {
            ARG_AUTO_LAUNCH_GAME => opts.auto_launch_game = true,
            ARG_AUTO_START_JOURNAL => {
                opts.auto_start_journal = true;
                opts.auto_start_mode = AUTO_START_JOURNAL.into();
            }
            ARG_AUTO_START_QUEUE => {
                opts.auto_start_journal = true;
                opts.auto_start_mode = AUTO_START_QUEUE.into();
            }
            ARG_START_MUTED => opts.start_muted = true,
            ARG_START_UNMUTED => opts.start_muted = false,
            ARG_DEFAULT_INPUT_LOCKED => opts.default_input_locked = true,
            ARG_DEFAULT_INPUT_UNLOCKED => opts.default_input_locked = false,
            _ => {}
        }
    }
    Some(opts)
}

pub fn build_child_iva_args_for_mode(auto_launch_game: bool, auto_start_mode: &str) -> String {
    let mut parts = vec![ARG_IN_CHILD_SESSION];
    if auto_launch_game {
        parts.push(ARG_AUTO_LAUNCH_GAME);
    }
    match auto_start_mode {
        AUTO_START_QUEUE => parts.push(ARG_AUTO_START_QUEUE),
        AUTO_START_JOURNAL => parts.push(ARG_AUTO_START_JOURNAL),
        _ => {}
    }
    parts.join(" ")
}

pub fn build_child_iva_args(auto_launch_game: bool, auto_start_journal: bool) -> String {
    let mode = if auto_start_journal {
        AUTO_START_JOURNAL
    } else {
        AUTO_START_OFF
    };
    build_child_iva_args_for_mode(auto_launch_game, mode)
}

pub fn parse_child_cli_flags_with_mode<I, S>(args: I) -> (bool, bool, bool, String)
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let mut in_child = false;
    let mut auto_game = false;
    let mut mode = AUTO_START_OFF;
    for arg in args {
        match arg.as_ref() {
            ARG_IN_CHILD_SESSION => in_child = true,
            ARG_AUTO_LAUNCH_GAME => auto_game = true,
            ARG_AUTO_START_QUEUE => mode = AUTO_START_QUEUE,
            ARG_AUTO_START_JOURNAL => {
                if mode != AUTO_START_QUEUE {
                    mode = AUTO_START_JOURNAL;
                }
            }
            _ => {}
        }
    }
    (in_child, auto_game, mode != AUTO_START_OFF, mode.into())
}

pub fn parse_child_cli_flags<I, S>(args: I) -> (bool, bool, bool)
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let (in_child, auto_game, auto_journal, _) = parse_child_cli_flags_with_mode(args);
    (in_child, auto_game, auto_journal)
}

