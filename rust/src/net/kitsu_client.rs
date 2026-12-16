use base64::Engine;
use reqwest::{Client, Method, Response};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct KitsuSessionInfo {
    pub authenticated: bool,
    pub api_url: String,
    pub token: String,
    #[serde(default)]
    pub refresh_token: String,
    #[serde(default)]
    pub user_id: String,
    pub user_name: String,
    #[serde(default)]
    pub verify_ssl: bool,
    pub active_project_id: String,
    pub active_project_name: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct KitsuProject {
    pub id: String,
    pub name: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct KitsuNamedItem {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub short_name: String,
    #[serde(default)]
    pub parent_id: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct KitsuTaskStatus {
    pub id: String,
    pub name: String,
    pub short_name: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct KitsuPerson {
    pub id: String,
    pub full_name: String,
    #[serde(default)]
    pub email: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct KitsuTaskEntry {
    pub id: String,
    pub task_type: String,
    pub status: String,
    pub status_short: String,
    pub status_id: String,
    #[serde(default)]
    pub assignees: Vec<String>,
    #[serde(default)]
    pub assignee_ids: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct KitsuShotRecord {
    pub id: String,
    pub name: String,
    pub episode_name: String,
    pub sequence_name: String,
    pub nb_frames: Option<i64>,
    pub thumbnail_id: String,
    pub summary: String,
    #[serde(default)]
    pub tasks: HashMap<String, KitsuTaskEntry>,
    #[serde(default)]
    pub assignees: Vec<String>,
    #[serde(default)]
    pub assignee_ids: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct KitsuCommentItem {
    pub id: String,
    pub created_at: String,
    pub author: String,
    pub status_label: String,
    pub text: String,
}

pub fn normalize_api_url(host: &str) -> String {
    let mut u = host.trim().trim_end_matches('/').to_string();
    if u.is_empty() {
        return u;
    }
    if !u.starts_with("http://") && !u.starts_with("https://") {
        u = format!("https://{u}");
    }
    if !u.ends_with("/api") {
        u = format!("{u}/api");
    }
    u
}

pub fn extract_shot_frames(kshot: &Value) -> Option<i64> {
    if let Some(n) = kshot.get("nb_frames").and_then(|v| v.as_i64()) {
        if n > 0 {
            return Some(n);
        }
    }
    if let Some(s) = kshot.get("nb_frames").and_then(|v| v.as_str()) {
        if let Ok(n) = s.trim().parse::<i64>() {
            if n > 0 {
                return Some(n);
            }
        }
    }
    if let Some(data) = kshot.get("data").and_then(|v| v.as_object()) {
        let fin = data
            .get("frame_in")
            .and_then(|v| v.as_i64().or_else(|| v.as_str()?.trim().parse().ok()));
        let fout = data
            .get("frame_out")
            .and_then(|v| v.as_i64().or_else(|| v.as_str()?.trim().parse().ok()));
        if let (Some(a), Some(b)) = (fin, fout) {
            if b >= a {
                return Some(b - a + 1);
            }
        }
    }
    None
}

pub fn find_task_status<'a>(statuses: &'a [KitsuTaskStatus], target: &str) -> Option<&'a KitsuTaskStatus> {
    let norm = |s: &str| -> String {
        s.chars()
            .filter(|c| !c.is_whitespace())
            .flat_map(|c| c.to_lowercase())
            .collect()
    };
    let wanted = norm(target);
    if wanted.is_empty() {
        return None;
    }
    statuses
        .iter()
        .find(|st| norm(&st.name) == wanted || norm(&st.short_name) == wanted)
}

pub fn filter_shots_quick_fetch(
    shots: &[KitsuShotRecord],
    task_type: &str,
    statuses: &[String],
    assignees: &[String],
    current_user_id: &str,
) -> Vec<KitsuShotRecord> {
    let tt_want = task_type.trim().to_ascii_lowercase();
    let st_wants: HashSet<String> = statuses
        .iter()
        .map(|s| s.trim().to_ascii_lowercase())
        .filter(|s| !s.is_empty())
        .collect();
    let as_wants: HashSet<String> = assignees
        .iter()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();

    shots
        .iter()
        .filter(|shot| {
            let scoped_tasks: Vec<&KitsuTaskEntry> = if !tt_want.is_empty() {
                shot.tasks
                    .iter()
                    .filter(|(k, _)| k.trim().to_ascii_lowercase() == tt_want)
                    .map(|(_, v)| v)
                    .collect()
            } else {
                shot.tasks.values().collect()
            };

            if !tt_want.is_empty() && scoped_tasks.is_empty() {
                return false;
            }

            if !st_wants.is_empty() {
                let st_ok = scoped_tasks.iter().any(|t| {
                    st_wants.contains(&t.status.trim().to_ascii_lowercase())
                        || st_wants.contains(&t.status_short.trim().to_ascii_lowercase())
                });
                if !st_ok {
                    return false;
                }
            }

            if !as_wants.is_empty() {
                let mut matched_as = false;
                for want in &as_wants {
                    if want == "__ME__" {
                        if !current_user_id.is_empty()
                            && scoped_tasks
                                .iter()
                                .any(|t| t.assignee_ids.iter().any(|id| id == current_user_id))
                        {
                            matched_as = true;
                            break;
                        }
                    } else if want == "__NONE__" {
                        if scoped_tasks.iter().all(|t| t.assignees.is_empty()) {
                            matched_as = true;
                            break;
                        }
                    } else {
                        let w_low = want.to_ascii_lowercase();
                        if scoped_tasks
                            .iter()
                            .any(|t| t.assignees.iter().any(|a| a.to_ascii_lowercase() == w_low))
                        {
                            matched_as = true;
                            break;
                        }
                    }
                }
                if !matched_as {
                    return false;
                }
            }
            true
        })
        .cloned()
        .collect()
}

pub async fn probe_sso_session() -> Option<KitsuSessionInfo> {
    let env_url = env::var("KITSU_GATEWAY_URL")
        .or_else(|_| env::var("KITSU_URL"))
        .unwrap_or_default();
    let env_token = env::var("KITSU_ACCESS_TOKEN").unwrap_or_default();
    let env_pid = env::var("KITSU_ACTIVE_PROJECT_ID").unwrap_or_default();
    if !env_url.trim().is_empty() && !env_token.trim().is_empty() {
        return Some(KitsuSessionInfo {
            authenticated: true,
            api_url: normalize_api_url(&env_url),
            token: env_token,
            refresh_token: String::new(),
            user_id: env::var("KITSU_USER_ID").unwrap_or_default(),
            user_name: env::var("KITSU_USER_NAME").unwrap_or_else(|_| "Kitsu User".into()),
            verify_ssl: false,
            active_project_id: env_pid,
            active_project_name: env::var("KITSU_ACTIVE_PROJECT_NAME").unwrap_or_default(),
        });
    }

    let session_url = env::var("KITSU_DOCKER_SESSION_URL")
        .unwrap_or_else(|_| "http://127.0.0.1:47900/api/kitsu/session".into());
    if let Ok(client) = Client::builder()
        .no_proxy()
        .timeout(Duration::from_millis(900))
        .build()
    {
        if let Ok(resp) = client.get(&session_url).send().await {
            if resp.status().is_success() {
                if let Ok(val) = resp.json::<Value>().await {
                    if val.get("authenticated").and_then(|v| v.as_bool()) == Some(true) {
                        let api = val
                            .get("gateway_api_url")
                            .or_else(|| val.get("kitsu_url"))
                            .and_then(|v| v.as_str())
                            .unwrap_or("");
                        let tok = val
                            .get("access_token")
                            .and_then(|v| v.as_str())
                            .unwrap_or("");
                        if !api.is_empty() && !tok.is_empty() {
                            return Some(KitsuSessionInfo {
                                authenticated: true,
                                api_url: normalize_api_url(api),
                                token: tok.to_string(),
                                refresh_token: val
                                    .get("refresh_token")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("")
                                    .to_string(),
                                user_id: val
                                    .get("user_id")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("")
                                    .to_string(),
                                user_name: val
                                    .get("user_name")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("Kitsu User")
                                    .to_string(),
                                verify_ssl: false,
                                active_project_id: val
                                    .get("active_project_id")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("")
                                    .to_string(),
                                active_project_name: val
                                    .get("active_project_name")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("")
                                    .to_string(),
                            });
                        }
                    }
                }
            }
        }
    }

    let session_file: PathBuf = dirs::home_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join(".kitsu_docker")
        .join("kitsu_session.json");
    if let Ok(raw) = fs::read_to_string(session_file) {
        if let Ok(val) = serde_json::from_str::<Value>(&raw) {
            let api = val
                .get("gateway_api_url")
                .or_else(|| val.get("kitsu_url"))
                .and_then(|v| v.as_str())
                .unwrap_or("");
            let tok = val
                .get("access_token")
                .and_then(|v| v.as_str())
                .unwrap_or("");
            if !api.is_empty() && !tok.is_empty() {
                return Some(KitsuSessionInfo {
                    authenticated: true,
                    api_url: normalize_api_url(api),
                    token: tok.to_string(),
                    refresh_token: val
                        .get("refresh_token")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                    user_id: val
                        .get("user_id")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                    user_name: val
                        .get("user_name")
                        .and_then(|v| v.as_str())
                        .unwrap_or("Kitsu User")
                        .to_string(),
                    verify_ssl: false,
                    active_project_id: val
                        .get("active_project_id")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                    active_project_name: val
                        .get("active_project_name")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                });
            }
        }
    }

    None
}

#[derive(Clone)]
pub struct KitsuApi {
    client_strict: Client,
    client_insecure: Client,
}

impl KitsuApi {
    pub fn new() -> Self {
        let client_strict = Client::builder()
            .timeout(Duration::from_secs(20))
            .build()
            .unwrap_or_else(|_| Client::new());
        let client_insecure = Client::builder()
            .timeout(Duration::from_secs(20))
            .danger_accept_invalid_certs(true)
            .build()
            .unwrap_or_else(|_| Client::new());
        Self {
            client_strict,
            client_insecure,
        }
    }

    fn client(&self, verify_ssl: bool) -> &Client {
        if verify_ssl {
            &self.client_strict
        } else {
            &self.client_insecure
        }
    }

    async fn send_authed(
        &self,
        session: &mut KitsuSessionInfo,
        method: Method,
        rel_path: &str,
        body: Option<&Value>,
    ) -> Result<Response, String> {
        let base = normalize_api_url(&session.api_url);
        let url = format!("{base}/{}", rel_path.trim_start_matches('/'));
        let c = self.client(session.verify_ssl);

        let build_req = |tok: &str| {
            let mut rb = c.request(method.clone(), &url).bearer_auth(tok);
            if let Some(b) = body {
                rb = rb.json(b);
            }
            rb
        };

        let resp = build_req(&session.token)
            .send()
            .await
            .map_err(|e| format!("Kitsu request failed ({rel_path}): {e}"))?;

        if resp.status().as_u16() == 401 && !session.refresh_token.is_empty() {
            if self.refresh_token(session).await {
                return build_req(&session.token)
                    .send()
                    .await
                    .map_err(|e| format!("Kitsu retry failed ({rel_path}): {e}"));
            }
        }
        Ok(resp)
    }

    pub async fn refresh_token(&self, session: &mut KitsuSessionInfo) -> bool {
        if session.refresh_token.is_empty() {
            return false;
        }
        let base = normalize_api_url(&session.api_url);
        let url = format!("{base}/auth/refresh-token");
        let resp = match self
            .client(session.verify_ssl)
            .get(&url)
            .bearer_auth(&session.refresh_token)
            .send()
            .await
        {
            Ok(r) => r,
            Err(_) => return false,
        };
        if !resp.status().is_success() {
            return false;
        }
        if let Ok(val) = resp.json::<Value>().await {
            if let Some(tok) = val.get("access_token").and_then(|v| v.as_str()) {
                session.token = tok.to_string();
                return true;
            }
        }
        false
    }

    pub async fn login(
        &self,
        host: &str,
        email: &str,
        password: &str,
        totp: &str,
        verify_ssl: bool,
    ) -> Result<KitsuSessionInfo, String> {
        let api_url = normalize_api_url(host);
        let url = format!("{api_url}/auth/login");
        let mut payload = serde_json::json!({ "email": email, "password": password });
        if !totp.trim().is_empty() {
            payload["totp"] = Value::String(totp.trim().to_string());
        }
        let resp = self
            .client(verify_ssl)
            .post(&url)
            .json(&payload)
            .send()
            .await
            .map_err(|e| format!("Kitsu login failed: {e}"))?;
        if !resp.status().is_success() {
            return Err(format!("Kitsu login HTTP {}", resp.status()));
        }
        let val: Value = resp
            .json()
            .await
            .map_err(|e| format!("Invalid login JSON: {e}"))?;
        let token = val
            .get("access_token")
            .and_then(|v| v.as_str())
            .ok_or("Missing access_token in login response")?
            .to_string();
        let refresh_token = val
            .get("refresh_token")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let user_id = val
            .get("user")
            .and_then(|u| u.get("id"))
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let user_name = val
            .get("user")
            .and_then(|u| u.get("full_name").or_else(|| u.get("email")))
            .and_then(|v| v.as_str())
            .unwrap_or(email)
            .to_string();
        Ok(KitsuSessionInfo {
            authenticated: true,
            api_url,
            token,
            refresh_token,
            user_id,
            user_name,
            verify_ssl,
            active_project_id: String::new(),
            active_project_name: String::new(),
        })
    }

    pub async fn connect_with_token(
        &self,
        host: &str,
        token: &str,
        verify_ssl: bool,
    ) -> Result<KitsuSessionInfo, String> {
        let mut session = KitsuSessionInfo {
            authenticated: false,
            api_url: normalize_api_url(host),
            token: token.trim().to_string(),
            verify_ssl,
            ..Default::default()
        };
        let resp = self
            .send_authed(&mut session, Method::GET, "auth/authenticated", None)
            .await?;
        if !resp.status().is_success() {
            return Err(format!("Token auth failed HTTP {}", resp.status()));
        }
        let val: Value = resp.json().await.map_err(|e| format!("JSON error: {e}"))?;
        if val.get("authenticated").and_then(|v| v.as_bool()) != Some(true) {
            return Err("Invalid or expired Kitsu token".into());
        }
        session.authenticated = true;
        if let Some(u) = val.get("user") {
            session.user_id = u.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
            session.user_name = u
                .get("full_name")
                .or_else(|| u.get("email"))
                .and_then(|v| v.as_str())
                .unwrap_or("Kitsu User")
                .to_string();
        }
        Ok(session)
    }

    pub async fn logout(&self, session: &mut KitsuSessionInfo) {
        if !session.token.is_empty() && !session.api_url.is_empty() {
            let _ = self
                .send_authed(session, Method::GET, "auth/logout", None)
                .await;
        }
        session.authenticated = false;
        session.token.clear();
        session.refresh_token.clear();
    }

    pub async fn list_projects(
        &self,
        session: &mut KitsuSessionInfo,
        open_only: bool,
    ) -> Result<Vec<KitsuProject>, String> {
        let ep = if open_only {
            "data/projects/open"
        } else {
            "data/projects"
        };
        let resp = self.send_authed(session, Method::GET, ep, None).await?;
        if !resp.status().is_success() {
            return Err(format!("Projects HTTP {}", resp.status()));
        }
        let arr: Vec<Value> = resp.json().await.map_err(|e| format!("JSON error: {e}"))?;
        let mut out: Vec<KitsuProject> = arr
            .into_iter()
            .filter_map(|v| {
                Some(KitsuProject {
                    id: v.get("id")?.as_str()?.to_string(),
                    name: v.get("name")?.as_str()?.to_string(),
                })
            })
            .collect();
        out.sort_by(|a, b| a.name.to_lowercase().cmp(&b.name.to_lowercase()));
        Ok(out)
    }

    pub async fn list_episodes(
        &self,
        session: &mut KitsuSessionInfo,
        project_id: &str,
    ) -> Result<Vec<KitsuNamedItem>, String> {
        let ep = format!("data/projects/{project_id}/episodes");
        let resp = self.send_authed(session, Method::GET, &ep, None).await?;
        if !resp.status().is_success() {
            return Ok(Vec::new());
        }
        let arr: Vec<Value> = resp.json().await.unwrap_or_default();
        let mut out: Vec<KitsuNamedItem> = arr
            .into_iter()
            .filter_map(|v| {
                Some(KitsuNamedItem {
                    id: v.get("id")?.as_str()?.to_string(),
                    name: v.get("name")?.as_str()?.to_string(),
                    ..Default::default()
                })
            })
            .collect();
        out.sort_by(|a, b| a.name.to_lowercase().cmp(&b.name.to_lowercase()));
        Ok(out)
    }

    pub async fn list_sequences(
        &self,
        session: &mut KitsuSessionInfo,
        project_id: &str,
        episode_id: Option<&str>,
    ) -> Result<Vec<KitsuNamedItem>, String> {
        let ep = match episode_id {
            Some(eid) if !eid.is_empty() => format!("data/episodes/{eid}/sequences"),
            _ => format!("data/projects/{project_id}/sequences"),
        };
        let resp = self.send_authed(session, Method::GET, &ep, None).await?;
        if !resp.status().is_success() {
            return Ok(Vec::new());
        }
        let arr: Vec<Value> = resp.json().await.unwrap_or_default();
        let mut out: Vec<KitsuNamedItem> = arr
            .into_iter()
            .filter_map(|v| {
                Some(KitsuNamedItem {
                    id: v.get("id")?.as_str()?.to_string(),
                    name: v.get("name")?.as_str()?.to_string(),
                    parent_id: v
                        .get("parent_id")
                        .and_then(|s| s.as_str())
                        .unwrap_or("")
                        .to_string(),
                    ..Default::default()
                })
            })
            .collect();
        out.sort_by(|a, b| a.name.to_lowercase().cmp(&b.name.to_lowercase()));
        Ok(out)
    }

    pub async fn list_task_types(
        &self,
        session: &mut KitsuSessionInfo,
        project_id: &str,
    ) -> Result<Vec<KitsuNamedItem>, String> {
        let mut arr: Vec<Value> = Vec::new();
        if !project_id.is_empty() {
            if let Ok(r) = self
                .send_authed(
                    session,
                    Method::GET,
                    &format!("data/projects/{project_id}/task-types"),
                    None,
                )
                .await
            {
                if r.status().is_success() {
                    arr = r.json().await.unwrap_or_default();
                }
            }
        }
        if arr.is_empty() {
            let r = self
                .send_authed(session, Method::GET, "data/task-types", None)
                .await?;
            if r.status().is_success() {
                arr = r.json().await.unwrap_or_default();
            }
        }
        let mut out: Vec<KitsuNamedItem> = arr
            .into_iter()
            .filter_map(|v| {
                Some(KitsuNamedItem {
                    id: v.get("id")?.as_str()?.to_string(),
                    name: v.get("name")?.as_str()?.to_string(),
                    short_name: v
                        .get("short_name")
                        .and_then(|s| s.as_str())
                        .unwrap_or("")
                        .to_string(),
                    ..Default::default()
                })
            })
            .collect();
        out.sort_by(|a, b| a.name.to_lowercase().cmp(&b.name.to_lowercase()));
        Ok(out)
    }

    pub async fn list_task_statuses(
        &self,
        session: &mut KitsuSessionInfo,
        project_id: &str,
    ) -> Result<Vec<KitsuTaskStatus>, String> {
        let mut arr: Vec<Value> = Vec::new();
        if !project_id.is_empty() {
            if let Ok(r) = self
                .send_authed(
                    session,
                    Method::GET,
                    &format!("data/projects/{project_id}/settings/task-status"),
                    None,
                )
                .await
            {
                if r.status().is_success() {
                    arr = r.json().await.unwrap_or_default();
                }
            }
        }
        if arr.is_empty() {
            let r = self
                .send_authed(session, Method::GET, "data/task-status", None)
                .await?;
            if !r.status().is_success() {
                return Err(format!("Task statuses HTTP {}", r.status()));
            }
            arr = r.json().await.unwrap_or_default();
        }
        let mut out: Vec<KitsuTaskStatus> = arr
            .into_iter()
            .filter_map(|v| {
                Some(KitsuTaskStatus {
                    id: v.get("id")?.as_str()?.to_string(),
                    name: v.get("name")?.as_str()?.to_string(),
                    short_name: v
                        .get("short_name")
                        .and_then(|s| s.as_str())
                        .unwrap_or("")
                        .to_string(),
                })
            })
            .collect();
        out.sort_by(|a, b| a.name.to_lowercase().cmp(&b.name.to_lowercase()));
        Ok(out)
    }

    pub async fn list_persons(&self, session: &mut KitsuSessionInfo) -> Vec<KitsuPerson> {
        let resp = match self
            .send_authed(session, Method::GET, "data/persons", None)
            .await
        {
            Ok(r) if r.status().is_success() => r,
            _ => return Vec::new(),
        };
        let arr: Vec<Value> = resp.json().await.unwrap_or_default();
        let mut out: Vec<KitsuPerson> = arr
            .into_iter()
            .filter_map(|v| {
                let id = v.get("id")?.as_str()?.to_string();
                let email = v
                    .get("email")
                    .and_then(|s| s.as_str())
                    .unwrap_or("")
                    .to_string();
                let full_name = v
                    .get("full_name")
                    .and_then(|s| s.as_str())
                    .map(|s| s.trim().to_string())
                    .filter(|s| !s.is_empty())
                    .unwrap_or_else(|| {
                        let first = v.get("first_name").and_then(|s| s.as_str()).unwrap_or("");
                        let last = v.get("last_name").and_then(|s| s.as_str()).unwrap_or("");
                        let combo = format!("{first} {last}").trim().to_string();
                        if combo.is_empty() {
                            email.clone()
                        } else {
                            combo
                        }
                    });
                Some(KitsuPerson {
                    id,
                    full_name,
                    email,
                })
            })
            .collect();
        out.sort_by(|a, b| a.full_name.to_lowercase().cmp(&b.full_name.to_lowercase()));
        out
    }

    pub async fn get_shots_enriched(
        &self,
        session: &mut KitsuSessionInfo,
        project_id: &str,
        episode_id: Option<&str>,
        sequence_id: Option<&str>,
        include_canceled: bool,
        include_tasks: bool,
    ) -> Result<Vec<KitsuShotRecord>, String> {
        let ep_path = match (sequence_id, episode_id) {
            (Some(sid), _) if !sid.is_empty() => format!("data/sequences/{sid}/shots"),
            (_, Some(eid)) if !eid.is_empty() => format!("data/episodes/{eid}/shots"),
            _ => format!("data/projects/{project_id}/shots"),
        };

        let mut s_ep = session.clone();
        let mut s_seq = session.clone();
        let (ep_res, seq_res, shots_resp) = tokio::join!(
            self.list_episodes(&mut s_ep, project_id),
            self.list_sequences(&mut s_seq, project_id, episode_id),
            self.send_authed(session, Method::GET, &ep_path, None),
        );
        let episodes = ep_res.unwrap_or_default();
        let ep_by_id: HashMap<String, String> =
            episodes.into_iter().map(|e| (e.id, e.name)).collect();
        let sequences = seq_res.unwrap_or_default();
        let seq_by_id: HashMap<String, KitsuNamedItem> =
            sequences.into_iter().map(|s| (s.id.clone(), s)).collect();

        let resp = shots_resp?;
        if !resp.status().is_success() {
            return Err(format!("Shots HTTP {}", resp.status()));
        }
        let raw_shots: Vec<Value> = resp.json().await.map_err(|e| format!("JSON error: {e}"))?;

        let mut tasks_by_shot: HashMap<String, HashMap<String, KitsuTaskEntry>> = HashMap::new();
        let mut assignees_by_shot: HashMap<String, HashSet<String>> = HashMap::new();
        let mut assignee_ids_by_shot: HashMap<String, HashSet<String>> = HashMap::new();

        if include_tasks {
            let mut s_tt = session.clone();
            let mut s_st = session.clone();
            let mut s_p = session.clone();
            let tasks_path = format!("data/projects/{project_id}/tasks");
            let (tts_res, sts_res, persons, tasks_res) = tokio::join!(
                self.list_task_types(&mut s_tt, project_id),
                self.list_task_statuses(&mut s_st, project_id),
                self.list_persons(&mut s_p),
                self.send_authed(session, Method::GET, &tasks_path, None),
            );
            let tts = tts_res.unwrap_or_default();
            let tt_map: HashMap<String, KitsuNamedItem> =
                tts.into_iter().map(|t| (t.id.clone(), t)).collect();

            let sts = sts_res.unwrap_or_default();
            let st_map: HashMap<String, KitsuTaskStatus> =
                sts.into_iter().map(|s| (s.id.clone(), s)).collect();

            let p_map: HashMap<String, String> =
                persons.into_iter().map(|p| (p.id, p.full_name)).collect();

            if let Ok(tr) = tasks_res
            {
                if tr.status().is_success() {
                    let raw_tasks: Vec<Value> = tr.json().await.unwrap_or_default();
                    for t in raw_tasks {
                        let eid = t
                            .get("entity_id")
                            .and_then(|v| v.as_str())
                            .unwrap_or("")
                            .to_string();
                        if eid.is_empty() {
                            continue;
                        }
                        let tt_id = t.get("task_type_id").and_then(|v| v.as_str()).unwrap_or("");
                        let tt_name = tt_map
                            .get(tt_id)
                            .map(|x| x.name.clone())
                            .or_else(|| {
                                t.get("task_type_name")
                                    .and_then(|v| v.as_str())
                                    .map(|s| s.to_string())
                            })
                            .unwrap_or_default();
                        if tt_name.trim().is_empty() {
                            continue;
                        }
                        let st_id = t
                            .get("task_status_id")
                            .and_then(|v| v.as_str())
                            .unwrap_or("")
                            .to_string();
                        let st_obj = st_map.get(&st_id);
                        let st_name = st_obj
                            .map(|s| s.name.clone())
                            .or_else(|| {
                                t.get("task_status_name")
                                    .and_then(|v| v.as_str())
                                    .map(|s| s.to_string())
                            })
                            .unwrap_or_default();
                        let st_short = st_obj
                            .map(|s| s.short_name.clone())
                            .unwrap_or_else(|| st_name.clone());

                        let mut t_assignees = Vec::new();
                        let mut t_assignee_ids = Vec::new();
                        if let Some(arr) = t.get("assignees").and_then(|v| v.as_array()) {
                            for a in arr {
                                let pid = a
                                    .as_str()
                                    .or_else(|| a.get("id").and_then(|x| x.as_str()))
                                    .unwrap_or("");
                                if pid.is_empty() {
                                    continue;
                                }
                                t_assignee_ids.push(pid.to_string());
                                assignee_ids_by_shot
                                    .entry(eid.clone())
                                    .or_default()
                                    .insert(pid.to_string());
                                let pname = p_map.get(pid).cloned().unwrap_or_else(|| pid.to_string());
                                t_assignees.push(pname.clone());
                                assignees_by_shot.entry(eid.clone()).or_default().insert(pname);
                            }
                        }

                        let entry = KitsuTaskEntry {
                            id: t
                                .get("id")
                                .and_then(|v| v.as_str())
                                .unwrap_or("")
                                .to_string(),
                            task_type: tt_name.clone(),
                            status: st_name,
                            status_short: st_short,
                            status_id: st_id,
                            assignees: t_assignees,
                            assignee_ids: t_assignee_ids,
                        };
                        tasks_by_shot
                            .entry(eid)
                            .or_default()
                            .insert(tt_name, entry);
                    }
                }
            }
        }

        let mut results = Vec::new();
        for ks in raw_shots {
            if !include_canceled && ks.get("canceled").and_then(|v| v.as_bool()) == Some(true) {
                continue;
            }
            let id = ks
                .get("id")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let name = ks
                .get("name")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string();
            if id.is_empty() || name.is_empty() {
                continue;
            }

            let pid = ks
                .get("parent_id")
                .or_else(|| ks.get("sequence_id"))
                .and_then(|v| v.as_str())
                .unwrap_or("");
            let seq_obj = seq_by_id.get(pid);
            let sequence_name = seq_obj
                .map(|s| s.name.clone())
                .or_else(|| {
                    ks.get("sequence_name")
                        .and_then(|v| v.as_str())
                        .map(|s| s.to_string())
                })
                .unwrap_or_default();
            let ep_id = seq_obj
                .map(|s| s.parent_id.as_str())
                .filter(|s| !s.is_empty())
                .or_else(|| ks.get("episode_id").and_then(|v| v.as_str()))
                .unwrap_or("");
            let episode_name = ep_by_id
                .get(ep_id)
                .cloned()
                .or_else(|| {
                    ks.get("episode_name")
                        .and_then(|v| v.as_str())
                        .map(|s| s.to_string())
                })
                .unwrap_or_default();

            let tasks = tasks_by_shot.remove(&id).unwrap_or_default();
            let mut summary_parts: Vec<String> = tasks
                .iter()
                .map(|(tt, te)| {
                    let short_tt: String = tt.chars().take(4).collect();
                    let st = if te.status_short.is_empty() {
                        &te.status
                    } else {
                        &te.status_short
                    };
                    format!("{short_tt}:{st}")
                })
                .collect();
            summary_parts.sort();
            let summary = summary_parts
                .into_iter()
                .take(3)
                .collect::<Vec<_>>()
                .join(" | ");

            let mut assignees: Vec<String> = assignees_by_shot
                .remove(&id)
                .unwrap_or_default()
                .into_iter()
                .collect();
            assignees.sort();
            let mut assignee_ids: Vec<String> = assignee_ids_by_shot
                .remove(&id)
                .unwrap_or_default()
                .into_iter()
                .collect();
            assignee_ids.sort();

            results.push(KitsuShotRecord {
                id,
                name,
                episode_name,
                sequence_name,
                nb_frames: extract_shot_frames(&ks),
                thumbnail_id: ks
                    .get("preview_file_id")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string(),
                summary,
                tasks,
                assignees,
                assignee_ids,
            });
        }

        results.sort_by(|a, b| {
            (
                a.episode_name.to_lowercase(),
                a.sequence_name.to_lowercase(),
                a.name.to_lowercase(),
            )
                .cmp(&(
                    b.episode_name.to_lowercase(),
                    b.sequence_name.to_lowercase(),
                    b.name.to_lowercase(),
                ))
        });
        Ok(results)
    }

    pub async fn download_thumbnail_data_uri(
        &self,
        session: &mut KitsuSessionInfo,
        preview_file_id: &str,
    ) -> Option<String> {
        if preview_file_id.trim().is_empty() {
            return None;
        }
        let ep = format!("pictures/thumbnails/preview-files/{preview_file_id}.png");
        let resp = self.send_authed(session, Method::GET, &ep, None).await.ok()?;
        if !resp.status().is_success() {
            return None;
        }
        let bytes = resp.bytes().await.ok()?;
        if bytes.is_empty() {
            return None;
        }
        let b64 = base64::engine::general_purpose::STANDARD.encode(bytes);
        Some(format!("data:image/png;base64,{b64}"))
    }

    pub async fn get_task_comments(
        &self,
        session: &mut KitsuSessionInfo,
        task_id: &str,
        limit: usize,
    ) -> Result<Vec<KitsuCommentItem>, String> {
        let resp = self
            .send_authed(
                session,
                Method::GET,
                &format!("data/tasks/{task_id}/comments"),
                None,
            )
            .await?;
        if !resp.status().is_success() {
            return Err(format!("Comments HTTP {}", resp.status()));
        }
        let mut arr: Vec<Value> = resp.json().await.unwrap_or_default();
        arr.sort_by(|a, b| {
            let ca = a.get("created_at").and_then(|v| v.as_str()).unwrap_or("");
            let cb = b.get("created_at").and_then(|v| v.as_str()).unwrap_or("");
            cb.cmp(ca)
        });
        let out = arr
            .into_iter()
            .take(limit.max(1))
            .map(|c| {
                let person = c.get("person");
                let author = person
                    .and_then(|p| p.get("full_name").and_then(|v| v.as_str()))
                    .map(|s| s.to_string())
                    .filter(|s| !s.is_empty())
                    .unwrap_or_else(|| {
                        let f = person
                            .and_then(|p| p.get("first_name").and_then(|v| v.as_str()))
                            .unwrap_or("");
                        let l = person
                            .and_then(|p| p.get("last_name").and_then(|v| v.as_str()))
                            .unwrap_or("");
                        let full = format!("{f} {l}").trim().to_string();
                        if full.is_empty() { "User".into() } else { full }
                    });
                let status_label = c
                    .get("task_status")
                    .and_then(|st| {
                        st.get("short_name")
                            .or_else(|| st.get("name"))
                            .and_then(|v| v.as_str())
                    })
                    .unwrap_or("")
                    .to_string();
                KitsuCommentItem {
                    id: c
                        .get("id")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                    created_at: c
                        .get("created_at")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .chars()
                        .take(16)
                        .collect::<String>()
                        .replace('T', " "),
                    author,
                    status_label,
                    text: c
                        .get("text")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .trim()
                        .to_string(),
                }
            })
            .collect();
        Ok(out)
    }

    pub async fn get_shot_tasks(
        &self,
        session: &mut KitsuSessionInfo,
        shot_id: &str,
    ) -> Result<Vec<Value>, String> {
        let resp = self
            .send_authed(
                session,
                Method::GET,
                &format!("data/shots/{shot_id}/tasks"),
                None,
            )
            .await?;
        if !resp.status().is_success() {
            return Err(format!("Shot tasks HTTP {}", resp.status()));
        }
        Ok(resp.json().await.unwrap_or_default())
    }

    pub async fn add_preview(
        &self,
        session: &mut KitsuSessionInfo,
        task_id: &str,
        comment_id: &str,
        preview_path: &Path,
        revision: Option<i32>,
    ) -> Result<(), String> {
        let mut body = serde_json::json!({});
        if let Some(rev) = revision {
            body["revision"] = Value::Number(rev.into());
        }
        let add_ep = format!("actions/tasks/{task_id}/comments/{comment_id}/add-preview");
        let resp = self
            .send_authed(session, Method::POST, &add_ep, Some(&body))
            .await?;
        if !resp.status().is_success() {
            return Err(format!("add-preview HTTP {}", resp.status()));
        }
        let preview_obj: Value = resp.json().await.unwrap_or(Value::Null);
        let preview_id = preview_obj
            .get("id")
            .and_then(|v| v.as_str())
            .ok_or("Missing preview id from add-preview")?;

        // Step 2: Upload multipart file to pictures/preview-files/{preview_id}
        let bytes = fs::read(preview_path).map_err(|e| format!("Read preview failed: {e}"))?;
        let fname = preview_path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("preview.mp4")
            .to_string();
        let mime = if fname.to_ascii_lowercase().ends_with(".jpg")
            || fname.to_ascii_lowercase().ends_with(".jpeg")
        {
            "image/jpeg"
        } else {
            "video/mp4"
        };
        let part = reqwest::multipart::Part::bytes(bytes)
            .file_name(fname)
            .mime_str(mime)
            .map_err(|e| format!("Mime err: {e}"))?;
        let form = reqwest::multipart::Form::new().part("file", part);
        let up_url = format!(
            "{}/pictures/preview-files/{preview_id}",
            normalize_api_url(&session.api_url)
        );
        let up_resp = self
            .client(session.verify_ssl)
            .post(&up_url)
            .bearer_auth(&session.token)
            .multipart(form)
            .send()
            .await
            .map_err(|e| format!("Preview upload error: {e}"))?;
        if !up_resp.status().is_success() {
            return Err(format!("Preview upload HTTP {}", up_resp.status()));
        }

        // Step 3: Set main preview
        let _ = self
            .send_authed(
                session,
                Method::PUT,
                &format!("actions/preview-files/{preview_id}/set-main-preview"),
                Some(&serde_json::json!({})),
            )
            .await;

        Ok(())
    }

    pub async fn add_comment_attachment(
        &self,
        session: &mut KitsuSessionInfo,
        task_id: &str,
        comment_id: &str,
        file_path: &Path,
    ) -> Result<(), String> {
        let bytes = fs::read(file_path).map_err(|e| format!("Read attachment failed: {e}"))?;
        let fname = file_path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("attachment.jpg")
            .to_string();
        let low = fname.to_ascii_lowercase();
        let mime = if low.ends_with(".png") {
            "image/png"
        } else if low.ends_with(".webp") {
            "image/webp"
        } else if low.ends_with(".mp4") {
            "video/mp4"
        } else {
            "image/jpeg"
        };
        let part = reqwest::multipart::Part::bytes(bytes)
            .file_name(fname)
            .mime_str(mime)
            .map_err(|e| format!("Mime err: {e}"))?;
        let form = reqwest::multipart::Form::new().part("file", part);
        let url = format!(
            "{}/actions/tasks/{task_id}/comments/{comment_id}/add-attachment",
            normalize_api_url(&session.api_url)
        );
        let resp = self
            .client(session.verify_ssl)
            .post(&url)
            .bearer_auth(&session.token)
            .multipart(form)
            .send()
            .await
            .map_err(|e| format!("Attachment upload error: {e}"))?;
        if !resp.status().is_success() {
            return Err(format!("Attachment upload HTTP {}", resp.status()));
        }
        Ok(())
    }

    pub async fn update_shot_task(
        &self,
        session: &mut KitsuSessionInfo,
        project_id: &str,
        shot_id: &str,
        task_type_name: &str,
        status_name: &str,
        comment: &str,
        preview_path: Option<&Path>,
        revision: Option<i32>,
    ) -> Result<(), String> {
        if shot_id.trim().is_empty() {
            return Err("Shot has no Kitsu ID".into());
        }
        let task_types = self.list_task_types(session, project_id).await?;
        let tt_by_id: HashMap<String, String> =
            task_types.into_iter().map(|t| (t.id, t.name)).collect();

        let shot_tasks = self.get_shot_tasks(session, shot_id).await?;
        let wanted_tt = task_type_name.trim().to_ascii_lowercase();
        let target_task = shot_tasks
            .into_iter()
            .find(|t| {
                let tid = t.get("task_type_id").and_then(|v| v.as_str()).unwrap_or("");
                tt_by_id
                    .get(tid)
                    .map(|n| n.trim().to_ascii_lowercase() == wanted_tt)
                    .unwrap_or(false)
            })
            .ok_or_else(|| format!("Task column '{task_type_name}' not found on shot"))?;

        let task_id = target_task
            .get("id")
            .and_then(|v| v.as_str())
            .ok_or("Missing task id")?;

        let statuses = self.list_task_statuses(session, project_id).await?;
        let status_obj = find_task_status(&statuses, status_name)
            .ok_or_else(|| format!("Task status '{status_name}' not found in Kitsu project"))?;

        let body = serde_json::json!({
            "task_status_id": status_obj.id,
            "comment": comment,
            "checklist": [],
            "links": [],
        });
        let resp = self
            .send_authed(
                session,
                Method::POST,
                &format!("actions/tasks/{task_id}/comment"),
                Some(&body),
            )
            .await?;
        if !resp.status().is_success() {
            return Err(format!("Post comment HTTP {}", resp.status()));
        }
        let created: Value = resp.json().await.unwrap_or(Value::Null);
        let comment_id = created.get("id").and_then(|v| v.as_str()).unwrap_or("");

        if let Some(p) = preview_path {
            if p.is_file() && !comment_id.is_empty() {
                let ext = p
                    .extension()
                    .and_then(|e| e.to_str())
                    .unwrap_or("")
                    .to_ascii_lowercase();
                if matches!(ext.as_str(), "jpg" | "jpeg" | "png" | "webp" | "tif" | "tiff") {
                    self.add_comment_attachment(session, task_id, comment_id, p)
                        .await?;
                } else {
                    self.add_preview(session, task_id, comment_id, p, revision)
                        .await?;
                }
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_kitsu_status_matching_and_frame_extraction() {
        let statuses = vec![
            KitsuTaskStatus {
                id: "1".into(),
                name: "ĐợiCheck".into(),
                short_name: "WFA".into(),
            },
            KitsuTaskStatus {
                id: "2".into(),
                name: "Approved".into(),
                short_name: "APP".into(),
            },
        ];
        assert_eq!(find_task_status(&statuses, "đợi check").unwrap().id, "1");
        assert_eq!(find_task_status(&statuses, "wfa").unwrap().id, "1");
        assert_eq!(find_task_status(&statuses, "APP").unwrap().id, "2");

        let ks = serde_json::json!({
            "nb_frames": null,
            "data": { "frame_in": 1001, "frame_out": 1048 }
        });
        assert_eq!(extract_shot_frames(&ks), Some(48));
    }

    #[test]
    fn test_kitsu_quick_fetch_filtering() {
        let mut t1 = HashMap::new();
        t1.insert(
            "Compositing".into(),
            KitsuTaskEntry {
                id: "t1".into(),
                task_type: "Compositing".into(),
                status: "WIP".into(),
                status_short: "WIP".into(),
                status_id: "s1".into(),
                assignees: vec!["Thomas".into()],
                assignee_ids: vec!["u1".into()],
            },
        );
        let s1 = KitsuShotRecord {
            id: "sh1".into(),
            name: "SH_010".into(),
            tasks: t1,
            ..Default::default()
        };
        let s2 = KitsuShotRecord {
            id: "sh2".into(),
            name: "SH_020".into(),
            ..Default::default()
        };
        let res = filter_shots_quick_fetch(
            &[s1, s2],
            "Compositing",
            &["WIP".into()],
            &["__ME__".into()],
            "u1",
        );
        assert_eq!(res.len(), 1);
        assert_eq!(res[0].name, "SH_010");
    }
}
