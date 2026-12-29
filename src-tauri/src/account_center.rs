use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    fs,
    path::{Path, PathBuf},
};

const CHANNELS_FILE: &str = "channels-v2.json";

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct LoginAccount {
    pub uuid: String,
    pub name: String,
    pub channel: String,
    pub last_login_time: Option<String>,
    pub included: bool,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct LoginAccountList {
    pub accounts: Vec<LoginAccount>,
    pub selected_uuid: String,
    pub source: String,
    pub warning: Option<String>,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct LoginAccountSyncResult {
    pub imported: usize,
    pub local_total: usize,
    pub native_total: usize,
}

#[derive(Debug, Deserialize)]
struct RawAccount {
    #[serde(default)]
    uuid: String,
    #[serde(default)]
    name: String,
    #[serde(default)]
    last_login_time: Value,
    #[serde(default)]
    login_info: Value,
    #[serde(default)]
    included: bool,
}

#[derive(Debug, Deserialize)]
struct WrappedAccounts {
    #[serde(default)]
    channels: Vec<RawAccount>,
    #[serde(default)]
    accounts: Vec<RawAccount>,
}

fn account_file() -> Result<PathBuf, String> {
    let settings = crate::config::user_path()?;
    let root = settings.parent().ok_or("助手数据目录无效")?;
    Ok(root.join("login-data").join("idv-login").join(CHANNELS_FILE))
}

fn native_account_file() -> Option<PathBuf> {
    let root = std::env::var_os("PROGRAMDATA")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(r"C:\ProgramData"));
    let path = root.join("idv-login").join(CHANNELS_FILE);
    path.is_file().then_some(path)
}

fn record_uuid(record: &Value) -> Option<&str> {
    record
        .get("uuid")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|uuid| !uuid.is_empty())
}

fn sync_from_paths(local_path: &Path, native_path: &Path) -> Result<LoginAccountSyncResult, String> {
    let native: Vec<Value> = serde_json::from_slice(
        &fs::read(native_path).map_err(|error| format!("无法读取原生账号库: {error}"))?,
    )
    .map_err(|_| "原生账号库格式无效".to_string())?;
    let mut local: Vec<Value> = if local_path.is_file() {
        serde_json::from_slice(
            &fs::read(local_path).map_err(|error| format!("无法读取助手账号库: {error}"))?,
        )
        .map_err(|_| "助手账号库格式无效".to_string())?
    } else {
        Vec::new()
    };
    let mut existing: std::collections::HashSet<String> = local
        .iter()
        .filter_map(record_uuid)
        .map(str::to_owned)
        .collect();
    let mut imported = 0;
    for record in &native {
        let Some(uuid) = record_uuid(record) else { continue };
        if existing.contains(uuid) {
            continue;
        }
        local.push(record.clone());
        existing.insert(uuid.to_owned());
        imported += 1;
    }
    if imported > 0 {
        if local_path.is_file() {
            let backup_name = local_path
                .file_name()
                .and_then(|name| name.to_str())
                .map(|name| format!("{name}.bak-sync"))
                .unwrap_or_else(|| "channels-v2.json.bak-sync".to_string());
            let backup = local_path.with_file_name(backup_name);
            fs::copy(local_path, &backup)
                .map_err(|error| format!("备份助手账号库失败: {error}"))?;
        }
        if let Some(parent) = local_path.parent() {
            fs::create_dir_all(parent).map_err(|error| format!("创建账号库目录失败: {error}"))?;
        }
        fs::write(
            local_path,
            serde_json::to_vec_pretty(&Value::Array(local.clone()))
                .map_err(|error| error.to_string())?,
        )
        .map_err(|error| format!("写入助手账号库失败: {error}"))?;
    }
    Ok(LoginAccountSyncResult {
        imported,
        local_total: local.len(),
        native_total: native.len(),
    })
}

pub fn sync_from_native() -> Result<LoginAccountSyncResult, String> {
    let local = account_file()?;
    let native = native_account_file()
        .ok_or("未找到 IDV-LOGIN 原生账号库（ProgramData\\idv-login）")?;
    if local == native {
        return Err("助手与原生工具使用同一账号库，无需同步".into());
    }
    sync_from_paths(&local, &native)
}

fn read_selected() -> String {
    crate::config::load()
        .ok()
        .and_then(|value| {
            value["automation"]["login_account_uuid"]
                .as_str()
                .map(str::to_owned)
        })
        .unwrap_or_default()
}

fn channel_of(record: &RawAccount) -> String {
    record
        .login_info
        .get("channel_name")
        .or_else(|| record.login_info.get("login_channel"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned()
}

fn time_of(value: &Value) -> Option<String> {
    match value {
        Value::String(text) if !text.trim().is_empty() => Some(text.clone()),
        Value::Number(number) => Some(number.to_string()),
        _ => None,
    }
}

fn display_name(record: &RawAccount) -> String {
    if !record.name.trim().is_empty() {
        return record.name.trim().to_owned();
    }
    let channel = channel_of(record);
    let user = record
        .login_info
        .get("user_info")
        .and_then(Value::as_object)
        .and_then(|info| {
            info.get("nickname")
                .or_else(|| info.get("name"))
                .or_else(|| info.get("user_id"))
                .and_then(Value::as_str)
        })
        .unwrap_or("");
    match (channel.is_empty(), user.is_empty()) {
        (false, false) => format!("{channel} {user}"),
        (false, true) => channel,
        (true, false) => user.to_owned(),
        (true, true) => record.uuid.clone(),
    }
}

pub fn load_from_path(path: &Path, selected_uuid: &str) -> Result<LoginAccountList, String> {
    let bytes = fs::read(path).map_err(|error| {
        if error.kind() == std::io::ErrorKind::PermissionDenied {
            "无权读取 IDV-LOGIN 账号库，请以管理员身份运行助手".to_string()
        } else {
            format!("无法读取 IDV-LOGIN 账号库 {}: {error}", path.display())
        }
    })?;
    let raw: Value = serde_json::from_slice(&bytes)
        .map_err(|_| "IDV-LOGIN 账号库格式无效".to_string())?;
    let records = if let Some(items) = raw.as_array() {
        items
            .iter()
            .filter_map(|item| serde_json::from_value::<RawAccount>(item.clone()).ok())
            .collect::<Vec<_>>()
    } else {
        let wrapped: WrappedAccounts = serde_json::from_value(raw)
            .map_err(|_| "IDV-LOGIN 账号库格式无效".to_string())?;
        if wrapped.channels.is_empty() {
            wrapped.accounts
        } else {
            wrapped.channels
        }
    };
    let mut accounts: Vec<LoginAccount> = records
        .into_iter()
        .filter(|record| !record.uuid.trim().is_empty())
        .map(|record| LoginAccount {
            uuid: record.uuid.clone(),
            name: display_name(&record),
            channel: channel_of(&record),
            last_login_time: time_of(&record.last_login_time),
            included: record.included,
        })
        .collect();
    accounts.sort_by(|left, right| {
        let left_selected = left.uuid == selected_uuid;
        let right_selected = right.uuid == selected_uuid;
        right_selected
            .cmp(&left_selected)
            .then_with(|| right.included.cmp(&left.included))
            .then_with(|| right.last_login_time.cmp(&left.last_login_time))
            .then_with(|| left.name.cmp(&right.name))
    });
    if accounts.is_empty() {
        return Err("IDV-LOGIN 账号库为空，请先在原生工具中登录一次账号".into());
    }
    Ok(LoginAccountList {
        accounts,
        selected_uuid: selected_uuid.to_owned(),
        source: "idv-login".into(),
        warning: None,
    })
}

pub fn list_accounts() -> Result<LoginAccountList, String> {
    let path = account_file()?;
    let selected = read_selected();
    load_from_path(&path, &selected)
}

pub fn is_official_channel(channel: &str) -> bool {
    let normalized = channel.trim().to_ascii_lowercase();
    let raw = channel.trim();
    matches!(
        normalized.as_str(),
        "netease" | "official" | "netease_global" | "pc"
    ) || matches!(raw, "官服" | "官方" | "网易" | "网易官服")
}

pub fn is_official_account(uuid: &str) -> bool {
    let target = uuid.trim();
    if target.is_empty() {
        return false;
    }
    list_accounts().ok().is_some_and(|list| {
        list.accounts
            .iter()
            .any(|account| account.uuid == target && is_official_channel(&account.channel))
    })
}

fn read_records_value(path: &Path) -> Result<(Value, bool), String> {
    let raw: Value = serde_json::from_slice(
        &fs::read(path).map_err(|error| format!("无法读取账号库: {error}"))?,
    )
    .map_err(|_| "IDV-LOGIN 账号库格式无效".to_string())?;
    let is_array = raw.is_array();
    Ok((raw, is_array))
}

fn write_records_atomic(path: &Path, raw: &Value) -> Result<(), String> {
    if path.is_file() {
        let backup = path.with_file_name(format!(
            "{}.bak-manage",
            path.file_name()
                .and_then(|name| name.to_str())
                .unwrap_or(CHANNELS_FILE)
        ));
        let _ = fs::copy(path, backup);
    }
    let tmp = path.with_file_name(format!(
        "{}.tmp",
        path.file_name()
            .and_then(|name| name.to_str())
            .unwrap_or(CHANNELS_FILE)
    ));
    let bytes = serde_json::to_vec_pretty(raw).map_err(|error| error.to_string())?;
    fs::write(&tmp, bytes).map_err(|error| format!("写入账号库临时文件失败: {error}"))?;
    fs::rename(&tmp, path).map_err(|error| format!("更新账号库失败: {error}"))
}

fn records_mut(raw: &mut Value) -> Option<&mut Vec<Value>> {
    if raw.is_array() {
        return raw.as_array_mut();
    }
    let obj = raw.as_object_mut()?;
    let key = if obj.contains_key("channels") {
        "channels"
    } else {
        "accounts"
    };
    obj.get_mut(key).and_then(Value::as_array_mut)
}

fn rename_in_path(path: &Path, uuid: &str, new_name: &str) -> Result<(), String> {
    let trimmed = new_name.trim();
    if uuid.trim().is_empty() || trimmed.is_empty() {
        return Err("账号 UUID 与新名称不能为空".into());
    }
    let (mut raw, _is_array) = read_records_value(path)?;
    let list = records_mut(&mut raw).ok_or("IDV-LOGIN 账号库格式无效")?;
    let target = list
        .iter_mut()
        .find(|item| record_uuid(item) == Some(uuid.trim()))
        .ok_or("未找到对应账号记录")?;
    target
        .as_object_mut()
        .ok_or("账号记录格式无效")?
        .insert("name".into(), Value::String(trimmed.to_owned()));
    write_records_atomic(path, &raw)
}

fn delete_in_path(path: &Path, uuid: &str) -> Result<(), String> {
    let target_uuid = uuid.trim();
    if target_uuid.is_empty() {
        return Err("账号 UUID 不能为空".into());
    }
    let (mut raw, _is_array) = read_records_value(path)?;
    let list = records_mut(&mut raw).ok_or("IDV-LOGIN 账号库格式无效")?;
    let before = list.len();
    list.retain(|item| record_uuid(item) != Some(target_uuid));
    if list.len() == before {
        return Err("未找到对应账号记录".into());
    }
    write_records_atomic(path, &raw)
}

pub fn select_account(uuid: &str, name: &str) -> Result<(), String> {
    if !uuid.trim().is_empty() {
        let path = account_file()?;
        let list = load_from_path(&path, uuid)?;
        if !list.accounts.iter().any(|account| account.uuid == uuid) {
            return Err("所选账号不在 IDV-LOGIN 账号库中".into());
        }
    }
    let mut settings = crate::config::load()?;
    let automation = settings
        .get_mut("automation")
        .and_then(Value::as_object_mut)
        .ok_or("助手设置缺少 automation")?;
    automation.insert(
        "login_account_uuid".into(),
        Value::String(uuid.trim().to_owned()),
    );
    automation.insert(
        "login_account_name".into(),
        Value::String(name.trim().to_owned()),
    );
    crate::config::save(&settings)
}

#[tauri::command]
pub fn list_login_accounts() -> Result<LoginAccountList, String> {
    list_accounts()
}

#[tauri::command]
pub fn select_login_account(uuid: String, name: String) -> Result<(), String> {
    select_account(&uuid, &name)
}

#[tauri::command]
pub fn clear_login_account_default() -> Result<(), String> {
    select_account("", "")
}

#[tauri::command]
pub fn rename_login_account(uuid: String, new_name: String) -> Result<(), String> {
    let path = account_file()?;
    rename_in_path(&path, &uuid, &new_name)?;
    if read_selected() == uuid.trim() {
        let _ = select_account(&uuid, new_name.trim());
    }
    Ok(())
}

#[tauri::command]
pub fn delete_login_account(uuid: String) -> Result<(), String> {
    let path = account_file()?;
    delete_in_path(&path, &uuid)?;
    if read_selected() == uuid.trim() {
        let _ = select_account("", "");
    }
    Ok(())
}

#[tauri::command]
pub fn sync_login_accounts() -> Result<LoginAccountSyncResult, String> {
    sync_from_native()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn account_list_sorts_selected_then_recent_and_hides_private_fields() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join(CHANNELS_FILE);
        fs::write(
            &path,
            r#"[
              {"uuid":"aaa","name":"OPPO oppo-932039","login_info":{"channel_name":"OPPO"},"last_login_time":"2026-12-07 10:00","included":true},
              {"uuid":"bbb","name":"","login_info":{"channel_name":"vivo","user_info":{"nickname":"小号"}},"last_login_time":"2026-12-08 10:00","included":false}
            ]"#,
        )
        .unwrap();
        let list = load_from_path(&path, "aaa").unwrap();
        assert_eq!(list.accounts.len(), 2);
        assert_eq!(list.accounts[0].uuid, "aaa");
        assert_eq!(list.accounts[1].name, "vivo 小号");
    }

    #[test]
    fn account_list_accepts_wrapped_channels() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join(CHANNELS_FILE);
        fs::write(
            &path,
            r#"{"channels":[{"uuid":"ccc","name":"测试号","login_info":{"login_channel":"oppo"}}]}"#,
        )
        .unwrap();
        let list = load_from_path(&path, "").unwrap();
        assert_eq!(list.accounts[0].name, "测试号");
        assert_eq!(list.accounts[0].channel, "oppo");
    }

    #[test]
    fn sync_adds_native_only_records_and_keeps_local_records() {
        let directory = tempfile::tempdir().unwrap();
        let local = directory.path().join("local.json");
        let native = directory.path().join("native.json");
        fs::write(
            &local,
            r#"[{"uuid":"aaa","name":"本地号","login_info":{"login_channel":"oppo"}}]"#,
        )
        .unwrap();
        fs::write(
            &native,
            r#"[{"uuid":"aaa","name":"原生号","login_info":{"login_channel":"oppo"}},
                {"uuid":"bbb","name":"新增号","login_info":{"login_channel":"vivo"}}]"#,
        )
        .unwrap();
        let result = sync_from_paths(&local, &native).unwrap();
        assert_eq!(result.imported, 1);
        assert_eq!(result.local_total, 2);
        let merged: Value = serde_json::from_slice(&fs::read(&local).unwrap()).unwrap();
        assert_eq!(merged.as_array().unwrap()[0]["name"], "本地号");
        assert!(directory.path().join("local.json.bak-sync").is_file());
    }

    #[test]
    fn official_channel_detection_and_rename_delete_work() {
        assert!(is_official_channel("netease"));
        assert!(is_official_channel("官服"));
        assert!(!is_official_channel("OPPO"));
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join(CHANNELS_FILE);
        fs::write(
            &path,
            r#"[{"uuid":"aaa","name":"旧名","login_info":{"channel_name":"netease"}},
                {"uuid":"bbb","name":"OPPO号","login_info":{"channel_name":"OPPO"}}]"#,
        )
        .unwrap();
        rename_in_path(&path, "aaa", "官服主号").unwrap();
        assert_eq!(load_from_path(&path, "aaa").unwrap().accounts[0].name, "官服主号");
        delete_in_path(&path, "bbb").unwrap();
        let after = load_from_path(&path, "").unwrap();
        assert_eq!(after.accounts.len(), 1);
        assert_eq!(after.accounts[0].uuid, "aaa");
        assert!(directory.path().join("channels-v2.json.bak-manage").is_file());
    }
}

