use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

pub const CHILD_SESSION_WIDTH: i32 = 1920;
pub const CHILD_SESSION_HEIGHT: i32 = 1080;

pub const ARG_CHILD_SESSION_HOST: &str = "--child-session-host";
pub const ARG_IN_CHILD_SESSION: &str = "--in-child-session";
pub const ARG_AUTO_LAUNCH_GAME: &str = "--auto-launch-game";
pub const ARG_AUTO_START_JOURNAL: &str = "--auto-start-journal";
pub const ARG_START_MUTED: &str = "--start-muted";
pub const ARG_START_UNMUTED: &str = "--start-unmuted";

fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ChildSessionSettings {
    pub auto_launch_game: bool,
    pub auto_start_journal: bool,
    pub start_muted: bool,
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
            start_muted: true,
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
    if !section.get("start_muted").is_some_and(Value::is_boolean) {
        section["start_muted"] = json!(defaults.start_muted);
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
    ChildSessionSettings {
        auto_launch_game: section
            .get("auto_launch_game")
            .and_then(Value::as_bool)
            .unwrap_or(defaults.auto_launch_game),
        auto_start_journal: section
            .get("auto_start_journal")
            .and_then(Value::as_bool)
            .unwrap_or(defaults.auto_start_journal),
        start_muted: section
            .get("start_muted")
            .and_then(Value::as_bool)
            .unwrap_or(defaults.start_muted),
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
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HostCliOptions {
    pub auto_launch_game: bool,
    pub auto_start_journal: bool,
    pub start_muted: bool,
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
    let mut opts = HostCliOptions {
        auto_launch_game: defaults.auto_launch_game,
        auto_start_journal: defaults.auto_start_journal,
        start_muted: defaults.start_muted,
        suppress_gameviewer: defaults.suppress_gameviewer,
    };
    for arg in &items {
        match arg.as_str() {
            ARG_AUTO_LAUNCH_GAME => opts.auto_launch_game = true,
            ARG_AUTO_START_JOURNAL => opts.auto_start_journal = true,
            ARG_START_MUTED => opts.start_muted = true,
            ARG_START_UNMUTED => opts.start_muted = false,
            _ => {}
        }
    }
    Some(opts)
}

pub fn build_child_iva_args(auto_launch_game: bool, auto_start_journal: bool) -> String {
    let mut parts = vec![ARG_IN_CHILD_SESSION];
    if auto_launch_game {
        parts.push(ARG_AUTO_LAUNCH_GAME);
    }
    if auto_start_journal {
        parts.push(ARG_AUTO_START_JOURNAL);
    }
    parts.join(" ")
}

pub fn parse_child_cli_flags<I, S>(args: I) -> (bool, bool, bool)
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let mut in_child = false;
    let mut auto_game = false;
    let mut auto_journal = false;
    for arg in args {
        match arg.as_ref() {
            ARG_IN_CHILD_SESSION => in_child = true,
            ARG_AUTO_LAUNCH_GAME => auto_game = true,
            ARG_AUTO_START_JOURNAL => auto_journal = true,
            _ => {}
        }
    }
    (in_child, auto_game, auto_journal)
}

