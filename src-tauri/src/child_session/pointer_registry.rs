//! Pointer-settings capture/restore for the child session (A4).
//!
//! The RDP clone inherits the interactive desktop's pointer acceleration
//! settings. Before normalizing them we read the current HKCU values, restore
//! them on disconnect/exit, and only touch `HKCU\Control Panel\Mouse`. The main
//! desktop's settings are never written from here; call these only in the
//! child-session context.

use serde::{Deserialize, Serialize};
use std::io::Result;
use std::path::{Path, PathBuf};
use winreg::{enums::KEY_WRITE, RegKey};

const MOUSE_KEY: &str = r"Control Panel\Mouse";
const SENSITIVITY: &str = "MouseSensitivity";
const SPEED: &str = "MouseSpeed";
/// Conservative default: sensitivity 10 (mid), acceleration off.
const DEFAULT_SENSITIVITY: &str = "10";
const DEFAULT_SPEED: &str = "0";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PointerSettings {
    pub sensitivity: String,
    pub speed: String,
}

impl PointerSettings {
    pub fn normalized() -> Self {
        Self {
            sensitivity: DEFAULT_SENSITIVITY.to_string(),
            speed: DEFAULT_SPEED.to_string(),
        }
    }
}

fn read_value(key: &winreg::RegKey, name: &str) -> String {
    key.get_value::<String, _>(name)
        .unwrap_or_else(|_| default_value(name).to_string())
}

fn default_value(name: &str) -> &'static str {
    match name {
        SENSITIVITY => DEFAULT_SENSITIVITY,
        SPEED => DEFAULT_SPEED,
        _ => "0",
    }
}

/// Validate a sensitivity string: integer 10..=20. Pure/offline-testable.
pub fn valid_sensitivity(value: &str) -> bool {
    value
        .parse::<i32>()
        .map(|v| (10..=20).contains(&v))
        .unwrap_or(false)
}

/// Validate a speed string: 0, 1 or 2. Pure/offline-testable.
pub fn valid_speed(value: &str) -> bool {
    matches!(value, "0" | "1" | "2")
}

fn backup_path() -> Option<PathBuf> {
    crate::config::user_path()
        .ok()?
        .parent()
        .map(|dir| dir.join("pointer_backup.json"))
}

fn read_registry_pointer_settings() -> Result<PointerSettings> {
    let hkcu = RegKey::predef(winreg::enums::HKEY_CURRENT_USER);
    let key = hkcu.open_subkey(MOUSE_KEY)?;
    Ok(PointerSettings {
        sensitivity: read_value(&key, SENSITIVITY),
        speed: read_value(&key, SPEED),
    })
}

fn write_registry_pointer_settings(settings: &PointerSettings) -> Result<()> {
    let hkcu = RegKey::predef(winreg::enums::HKEY_CURRENT_USER);
    let key = hkcu.open_subkey_with_flags(MOUSE_KEY, KEY_WRITE)?;
    key.set_value(SENSITIVITY, &settings.sensitivity)?;
    key.set_value(SPEED, &settings.speed)?;
    Ok(())
}

/// Capture the current HKCU pointer settings without changing them.
pub fn capture_pointer_settings() -> Result<PointerSettings> {
    read_registry_pointer_settings()
}

pub(crate) fn normalize_with_backup<R, W>(
    backup_file: &Path,
    read_current: R,
    write_values: W,
) -> Result<PointerSettings>
where
    R: FnOnce() -> Result<PointerSettings>,
    W: FnOnce(&PointerSettings) -> Result<()>,
{
    let original = if let Ok(bytes) = std::fs::read(backup_file) {
        if let Ok(saved) = serde_json::from_slice::<PointerSettings>(&bytes) {
            saved
        } else {
            let current = read_current()?;
            if let Some(parent) = backup_file.parent() {
                std::fs::create_dir_all(parent)?;
            }
            let payload = serde_json::to_vec(&current)
                .map_err(|err| std::io::Error::new(std::io::ErrorKind::Other, err))?;
            std::fs::write(backup_file, payload)?;
            current
        }
    } else {
        let current = read_current()?;
        if let Some(parent) = backup_file.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let payload = serde_json::to_vec(&current)
            .map_err(|err| std::io::Error::new(std::io::ErrorKind::Other, err))?;
        std::fs::write(backup_file, payload)?;
        current
    };
    write_values(&PointerSettings::normalized())?;
    Ok(original)
}

pub(crate) fn restore_with_backup<W>(
    backup_file: &Path,
    settings: &PointerSettings,
    write_values: W,
) -> Result<()>
where
    W: FnOnce(&PointerSettings) -> Result<()>,
{
    write_values(settings)?;
    match std::fs::remove_file(backup_file) {
        Ok(()) => Ok(()),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(err) => Err(err),
    }
}

#[allow(dead_code)]
pub(crate) fn recover_orphaned_backup_from<W>(backup_file: &Path, write_values: W) -> Result<bool>
where
    W: FnOnce(&PointerSettings) -> Result<()>,
{
    let bytes = match std::fs::read(backup_file) {
        Ok(bytes) => bytes,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => return Ok(false),
        Err(err) => return Err(err),
    };
    let Ok(saved) = serde_json::from_slice::<PointerSettings>(&bytes) else {
        return Ok(false);
    };
    restore_with_backup(backup_file, &saved, write_values)?;
    Ok(true)
}

/// Write normalized (sensitivity 10, acceleration off) values to HKCU.
pub fn normalize_pointer_settings() -> Result<PointerSettings> {
    if let Some(path) = backup_path() {
        return normalize_with_backup(
            &path,
            read_registry_pointer_settings,
            write_registry_pointer_settings,
        );
    }
    let captured = read_registry_pointer_settings()?;
    write_registry_pointer_settings(&PointerSettings::normalized())?;
    Ok(captured)
}

/// Restore previously captured HKCU pointer settings.
pub fn restore_pointer_settings(settings: &PointerSettings) -> Result<()> {
    if let Some(path) = backup_path() {
        return restore_with_backup(&path, settings, write_registry_pointer_settings);
    }
    write_registry_pointer_settings(settings)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sensitivity_range_is_validated_purely() {
        assert!(valid_sensitivity("10"));
        assert!(valid_sensitivity("15"));
        assert!(!valid_sensitivity("9"));
        assert!(!valid_sensitivity("21"));
        assert!(!valid_sensitivity("abc"));
    }

    #[test]
    fn speed_must_be_zero_to_two() {
        assert!(valid_speed("0"));
        assert!(valid_speed("1"));
        assert!(valid_speed("2"));
        assert!(!valid_speed("3"));
        assert!(!valid_speed(""));
    }

    #[test]
    fn normalized_defaults_are_conservative() {
        let defaults = PointerSettings::normalized();
        assert_eq!(defaults.sensitivity, "10");
        assert_eq!(defaults.speed, "0");
    }

    #[test]
    fn normalize_writes_backup_and_restores_cleanly() {
        let dir = tempfile::tempdir().unwrap();
        let backup = dir.path().join("pointer_backup.json");
        let live = std::cell::RefCell::new(PointerSettings {
            sensitivity: "7".into(),
            speed: "1".into(),
        });
        let orig = normalize_with_backup(
            &backup,
            || Ok(live.borrow().clone()),
            |next| {
                *live.borrow_mut() = next.clone();
                Ok(())
            },
        )
        .unwrap();
        assert_eq!(orig, PointerSettings { sensitivity: "7".into(), speed: "1".into() });
        assert_eq!(*live.borrow(), PointerSettings::normalized());
        assert!(backup.is_file());
        restore_with_backup(&backup, &orig, |next| {
            *live.borrow_mut() = next.clone();
            Ok(())
        })
        .unwrap();
        assert_eq!(*live.borrow(), orig);
        assert!(!backup.exists());
    }

    #[test]
    fn crash_relaunch_preserves_original_backup_instead_of_clobbering_with_normalized() {
        let dir = tempfile::tempdir().unwrap();
        let backup = dir.path().join("pointer_backup.json");
        let live = std::cell::RefCell::new(PointerSettings {
            sensitivity: "7".into(),
            speed: "1".into(),
        });
        let first = normalize_with_backup(
            &backup,
            || Ok(live.borrow().clone()),
            |next| {
                *live.borrow_mut() = next.clone();
                Ok(())
            },
        )
        .unwrap();
        assert_eq!(first.sensitivity, "7");
        // Simulated crash + relaunch while HKCU still holds normalized 10/0.
        let second = normalize_with_backup(
            &backup,
            || Ok(live.borrow().clone()),
            |next| {
                *live.borrow_mut() = next.clone();
                Ok(())
            },
        )
        .unwrap();
        assert_eq!(second, first);
    }

    #[test]
    fn recover_orphaned_backup_restores_and_removes_file() {
        let dir = tempfile::tempdir().unwrap();
        let backup = dir.path().join("pointer_backup.json");
        assert!(!recover_orphaned_backup_from(&backup, |_| Ok(())).unwrap());
        let saved = PointerSettings {
            sensitivity: "7".into(),
            speed: "1".into(),
        };
        std::fs::write(&backup, serde_json::to_vec(&saved).unwrap()).unwrap();
        let mut live = PointerSettings::normalized();
        let recovered = recover_orphaned_backup_from(&backup, |next| {
            live = next.clone();
            Ok(())
        })
        .unwrap();
        assert!(recovered);
        assert_eq!(live, saved);
        assert!(!backup.exists());
    }
}
