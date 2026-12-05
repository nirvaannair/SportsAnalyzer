//! Where the app lives, its settings (config/settings.toml + the dashboard's settings.local.json) and the
//! database address from .env. Nothing here is a tunable: every number salog uses comes from [logs].

use anyhow::{anyhow, Context, Result};
use serde_json::Value;
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};

/// The project folder: $SALOG_ROOT, else the first folder above the current one (or the program) that has
/// config/settings.toml.
pub fn find_root() -> Result<PathBuf> {
    if let Ok(root) = std::env::var("SALOG_ROOT") {
        return Ok(PathBuf::from(root));
    }
    let mut starts = vec![std::env::current_dir()?];
    if let Ok(exe) = std::env::current_exe() {
        starts.push(exe);
    }
    for start in starts {
        for dir in start.ancestors() {
            if dir.join("config").join("settings.toml").is_file() {
                return Ok(dir.to_path_buf());
            }
        }
    }
    Err(anyhow!("Can't find the SportsAnalyzer folder (config/settings.toml). Run salog inside it or set SALOG_ROOT."))
}

/// Dashboard edits (settings.local.json) on top of settings.toml, like backend/core/settings.py.
pub fn merge(base: &mut Value, patch: &Value) {
    match (base, patch) {
        (Value::Object(b), Value::Object(p)) => {
            for (key, value) in p {
                match b.get_mut(key) {
                    Some(existing) if existing.is_object() && value.is_object() => merge(existing, value),
                    _ => {
                        b.insert(key.clone(), value.clone());
                    }
                }
            }
        }
        (b, p) => *b = p.clone(),
    }
}

pub struct Settings(pub Value);

impl Settings {
    pub fn load(root: &Path) -> Result<Settings> {
        let text = fs::read_to_string(root.join("config").join("settings.toml")).context("reading config/settings.toml")?;
        let toml: toml::Value = toml::from_str(&text).context("config/settings.toml is not valid TOML")?;
        let mut value = serde_json::to_value(toml)?;
        let local = root.join("config").join("settings.local.json");
        if let Ok(text) = fs::read_to_string(&local) {
            if let Ok(patch) = serde_json::from_str::<Value>(&text) {
                merge(&mut value, &patch);
            }
        }
        Ok(Settings(value))
    }

    pub fn get(&self, path: &str) -> Result<&Value> {
        let mut node = &self.0;
        for part in path.split('.') {
            node = node.get(part).ok_or_else(|| anyhow!("Setting {path} is missing from config/settings.toml"))?;
        }
        Ok(node)
    }

    pub fn f64(&self, path: &str) -> Result<f64> {
        self.get(path)?.as_f64().ok_or_else(|| anyhow!("Setting {path} is not a number"))
    }

    pub fn str(&self, path: &str) -> Result<String> {
        Ok(self.get(path)?.as_str().ok_or_else(|| anyhow!("Setting {path} is not text"))?.to_string())
    }
}

/// KEY=VALUE lines of a .env file (quotes removed, comments skipped).
pub fn parse_env(text: &str) -> HashMap<String, String> {
    let mut out = HashMap::new();
    for line in text.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if let Some((key, value)) = line.split_once('=') {
            let value = value.trim().trim_matches('"').trim_matches('\'');
            out.insert(key.trim().trim_start_matches("export ").to_string(), value.to_string());
        }
    }
    out
}

/// The app's SQLAlchemy URL in the form the postgres crate takes: no driver suffix, and IPv4 for localhost
/// (Docker publishes the port on IPv4 only).
pub fn postgres_url(app_url: &str) -> String {
    let url = regex::Regex::new(r"^postgres(?:ql)?\+\w+://").unwrap().replace(app_url, "postgresql://");
    url.replace("@localhost:", "@127.0.0.1:").replace("@localhost/", "@127.0.0.1/")
}

pub fn database_url(root: &Path) -> Result<String> {
    let from_env = std::env::var("SPORTSANALYZER_DB_URL").ok();
    let file = fs::read_to_string(root.join(".env")).unwrap_or_default();
    let url = from_env
        .or_else(|| parse_env(&file).get("SPORTSANALYZER_DB_URL").cloned())
        .filter(|u| !u.trim().is_empty())
        .ok_or_else(|| anyhow!("SPORTSANALYZER_DB_URL is not set in .env"))?;
    Ok(postgres_url(&url))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn url_drops_the_driver_and_uses_ipv4() {
        assert_eq!(
            postgres_url("postgresql+asyncpg://u:p@localhost:5433/db"),
            "postgresql://u:p@127.0.0.1:5433/db"
        );
        assert_eq!(postgres_url("postgresql://u:p@db.local:5432/x"), "postgresql://u:p@db.local:5432/x");
    }

    #[test]
    fn env_lines_are_read() {
        let env = parse_env("# comment\nA=1\nSPORTSANALYZER_DB_URL=\"postgresql+asyncpg://u:p@localhost:5433/d\"\n\nB = two ");
        assert_eq!(env["A"], "1");
        assert_eq!(env["B"], "two");
        assert_eq!(env["SPORTSANALYZER_DB_URL"], "postgresql+asyncpg://u:p@localhost:5433/d");
    }

    #[test]
    fn local_settings_override_defaults() {
        let mut base = json!({"logs": {"keep_days": 14, "cli": {"tail": 40, "poll_seconds": 2.0}}});
        merge(&mut base, &json!({"logs": {"cli": {"tail": 10}}}));
        let s = Settings(base);
        assert_eq!(s.f64("logs.cli.tail").unwrap(), 10.0);
        assert_eq!(s.f64("logs.cli.poll_seconds").unwrap(), 2.0);
        assert_eq!(s.f64("logs.keep_days").unwrap(), 14.0);
        assert!(s.get("logs.missing").is_err());
    }

    #[test]
    fn real_settings_have_the_logs_section() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("..");
        let s = Settings::load(&root).unwrap();
        for key in ["logs.cli.tail", "logs.cli.poll_seconds", "logs.stall_cycles", "logs.summary_hours",
                    "logs.order_stuck_minutes", "logs.helper_silent_minutes", "automation.cycle_minutes",
                    "startup.api_port", "logs.keep_days"] {
            assert!(s.f64(key).is_ok(), "{key}");
        }
        assert!(s.str("logs.spool_file").is_ok());
        assert!(s.str("logs.window.title").is_ok());
    }
}
