#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    if let Some(code) = identityv_assistant_lib::maybe_run_child_session_launcher() {
        std::process::exit(code);
    }
    identityv_assistant_lib::write_child_session_boot_log();
    if let Some(code) = identityv_assistant_lib::maybe_run_child_session_host() {
        std::process::exit(code);
    }
    identityv_assistant_lib::run();
}

