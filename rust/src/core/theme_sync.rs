use notify::{EventKind, RecursiveMode, Watcher};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::PathBuf;
use tauri::{AppHandle, Emitter};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SharedThemePayload {
    pub theme_id: String,
    pub tokens: HashMap<String, String>,
}

pub fn default_theme_tokens() -> HashMap<String, String> {
    let mut t = HashMap::new();
    t.insert("bg_canvas".into(), "#14151A".into());
    t.insert("bg_panel".into(), "#1C1D24".into());
    t.insert("bg_card".into(), "#23252E".into());
    t.insert("bg_input".into(), "#111216".into());
    t.insert("bg_input_focus".into(), "#16181F".into());
    t.insert("bg_button".into(), "#262832".into());
    t.insert("bg_button_hover".into(), "#303340".into());
    t.insert("border".into(), "#2D2F3A".into());
    t.insert("border_strong".into(), "#3E4150".into());
    t.insert("accent_primary".into(), "#F4B41A".into());
    t.insert("accent_fg".into(), "#111216".into());
    t.insert("accent_selection".into(), "#2E8BFF".into());
    t.insert("accent_secondary".into(), "#3B82F6".into());
    t.insert("text_primary".into(), "#FFFFFF".into());
    t.insert("text_secondary".into(), "#A1A6B3".into());
    t.insert("text_muted".into(), "#686D7A".into());
    t.insert("success".into(), "#22C55E".into());
    t.insert("warning".into(), "#F59E0B".into());
    t.insert("danger".into(), "#EF4444".into());
    t
}

pub fn shared_theme_path() -> PathBuf {
    dirs::home_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join(".kitsu_docker")
        .join("shared_theme.json")
}

pub fn read_shared_theme() -> SharedThemePayload {
    let path = shared_theme_path();
    let mut tokens = default_theme_tokens();
    let mut theme_id = "score_studio_dark".to_string();

    if let Ok(raw) = fs::read_to_string(&path) {
        if let Ok(val) = serde_json::from_str::<serde_json::Value>(&raw) {
            if let Some(id) = val.get("theme_id").and_then(|v| v.as_str()) {
                theme_id = id.to_string();
            }
            if let Some(obj) = val.get("tokens").and_then(|v| v.as_object()) {
                for (k, v) in obj {
                    if let Some(s) = v.as_str() {
                        tokens.insert(k.clone(), s.to_string());
                    }
                }
            }
        }
    }
    SharedThemePayload { theme_id, tokens }
}

pub fn start_theme_watcher(app: AppHandle) {
    let path = shared_theme_path();
    let watch_dir = path
        .parent()
        .map(|p| p.to_path_buf())
        .unwrap_or_else(|| PathBuf::from("."));

    tauri::async_runtime::spawn(async move {
        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel::<()>();
        let _watcher = notify::recommended_watcher(move |res: notify::Result<notify::Event>| {
            if let Ok(ev) = res {
                match ev.kind {
                    EventKind::Modify(_) | EventKind::Create(_) => {
                        let _ = tx.send(());
                    }
                    _ => {}
                }
            }
        })
        .and_then(|mut w| {
            if watch_dir.exists() {
                w.watch(&watch_dir, RecursiveMode::NonRecursive)?;
            }
            Ok(w)
        });

        while rx.recv().await.is_some() {
            tokio::time::sleep(std::time::Duration::from_millis(80)).await;
            while rx.try_recv().is_ok() {}
            let payload = read_shared_theme();
            let _ = app.emit("theme-updated", payload);
        }
    });
}
