//! Reading events: from the log_events table (same columns and filters as backend/core/logstore.py) and from
//! the spool file, where events wait while the database can't be reached.

use anyhow::{anyhow, Result};
use chrono::{DateTime, Duration, Utc};
use postgres::types::ToSql;
use postgres::Client;
use serde_json::Value;
use std::fs;
use std::path::Path;

pub const LEVELS: [(&str, i16); 5] = [("debug", 10), ("info", 20), ("warning", 30), ("error", 40), ("critical", 50)];

pub fn level_no(name: &str) -> Result<i16> {
    let name = name.to_lowercase();
    let name = match name.as_str() {
        "warn" => "warning",
        "err" => "error",
        "crit" | "fatal" => "critical",
        other => other,
    };
    LEVELS
        .iter()
        .find(|(n, _)| *n == name)
        .map(|(_, v)| *v)
        .ok_or_else(|| anyhow!("Unknown level {name:?}: use debug, info, warning, error or critical"))
}

/// `2h`, `30m`, `1d`, `90s`, `1w` ago, or an RFC 3339 / `YYYY-MM-DD[THH:MM[:SS]]` time (local time if no zone).
pub fn parse_when(text: &str, now: DateTime<Utc>) -> Result<DateTime<Utc>> {
    let t = text.trim().to_lowercase();
    let re = regex::Regex::new(r"^(\d+(?:\.\d+)?)\s*([smhdw])$").unwrap();
    if let Some(c) = re.captures(&t) {
        let amount: f64 = c[1].parse()?;
        let seconds = amount
            * match &c[2] {
                "s" => 1.0,
                "m" => 60.0,
                "h" => 3600.0,
                "d" => 86400.0,
                _ => 604800.0,
            };
        return Ok(now - Duration::milliseconds((seconds * 1000.0) as i64));
    }
    if let Ok(dt) = DateTime::parse_from_rfc3339(text.trim()) {
        return Ok(dt.with_timezone(&Utc));
    }
    for format in ["%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"] {
        if let Ok(naive) = chrono::NaiveDateTime::parse_from_str(text.trim(), format) {
            return local(naive);
        }
    }
    if let Ok(day) = chrono::NaiveDate::parse_from_str(text.trim(), "%Y-%m-%d") {
        return local(day.and_hms_opt(0, 0, 0).unwrap());
    }
    Err(anyhow!("Can't read the time {text:?}: use e.g. 2h, 30m, 1d or 2026-12-05T10:00"))
}

fn local(naive: chrono::NaiveDateTime) -> Result<DateTime<Utc>> {
    use chrono::TimeZone;
    chrono::Local
        .from_local_datetime(&naive)
        .earliest()
        .map(|d| d.with_timezone(&Utc))
        .ok_or_else(|| anyhow!("{naive} doesn't exist in local time"))
}

#[derive(Debug, Clone, Default)]
pub struct Event {
    pub id: Option<i64>, // None: still in the spool file
    pub at: DateTime<Utc>,
    pub level: String,
    pub level_no: i16,
    pub component: String,
    pub message: String,
    pub process: Option<String>,
    pub pid: Option<i32>,
    pub run_id: Option<i32>,
    pub order_id: Option<i32>,
    pub match_id: Option<i32>,
    pub bet_id: Option<i32>,
    pub context: Option<Value>,
    pub exception: Option<String>,
}

#[derive(Debug, Clone, Default)]
pub struct Filter {
    pub min_level: Option<i16>,
    pub components: Vec<String>,
    pub since: Option<DateTime<Utc>>,
    pub until: Option<DateTime<Utc>>,
    pub text: Option<String>,
    pub regex: bool,
    pub run_id: Option<i32>,
    pub order_id: Option<i32>,
    pub match_id: Option<i32>,
}

/// The WHERE clause and its parameters ($1, $2...).
pub fn where_clause(f: &Filter) -> (String, Vec<Box<dyn ToSql + Sync>>) {
    let mut parts: Vec<String> = vec!["true".into()];
    let mut params: Vec<Box<dyn ToSql + Sync>> = Vec::new();
    let mut add = |sql: &str, value: Box<dyn ToSql + Sync>, parts: &mut Vec<String>| {
        params.push(value);
        parts.push(sql.replace('?', &format!("${}", params.len())));
    };
    if let Some(level) = f.min_level {
        add("level_no >= ?", Box::new(level), &mut parts);
    }
    if !f.components.is_empty() {
        add("component = ANY(?)", Box::new(f.components.clone()), &mut parts);
    }
    if let Some(since) = f.since {
        add("at >= ?", Box::new(since), &mut parts);
    }
    if let Some(until) = f.until {
        add("at <= ?", Box::new(until), &mut parts);
    }
    for (column, value) in [("run_id", f.run_id), ("order_id", f.order_id), ("match_id", f.match_id)] {
        if let Some(v) = value {
            add(&format!("{column} = ?"), Box::new(v), &mut parts);
        }
    }
    if let Some(text) = &f.text {
        if f.regex {
            add("(message ~* ? OR coalesce(exception, '') ~* ?)", Box::new(text.clone()), &mut parts);
        } else {
            add(
                "(message ILIKE ? OR coalesce(exception, '') ILIKE ?)",
                Box::new(format!("%{}%", text.replace('\\', "\\\\").replace('%', "\\%").replace('_', "\\_"))),
                &mut parts,
            );
        }
    }
    (parts.join(" AND "), params)
}

const COLUMNS: &str = "id, at, level, level_no, component, message, process, pid, run_id, order_id, match_id, \
                       bet_id, context, exception";

fn from_row(row: &postgres::Row) -> Event {
    Event {
        id: Some(row.get("id")),
        at: row.get("at"),
        level: row.get("level"),
        level_no: row.get("level_no"),
        component: row.get("component"),
        message: row.get("message"),
        process: row.get("process"),
        pid: row.get("pid"),
        run_id: row.get("run_id"),
        order_id: row.get("order_id"),
        match_id: row.get("match_id"),
        bet_id: row.get("bet_id"),
        context: row.get("context"),
        exception: row.get("exception"),
    }
}

/// The newest `limit` events matching the filter, oldest first (as a terminal reads).
pub fn latest(db: &mut Client, f: &Filter, limit: i64) -> Result<Vec<Event>> {
    let (clause, mut params) = where_clause(f);
    params.push(Box::new(limit));
    let sql = format!("SELECT {COLUMNS} FROM log_events WHERE {clause} ORDER BY id DESC LIMIT ${}", params.len());
    let refs: Vec<&(dyn ToSql + Sync)> = params.iter().map(|p| p.as_ref()).collect();
    let mut events: Vec<Event> = db.query(&sql, &refs)?.iter().map(from_row).collect();
    // in time order: events that waited in the spool file arrive with a later id than their time says
    events.sort_by_key(|e| (e.at, e.id));
    Ok(events)
}

/// Events after `after_id`, oldest first (for following).
pub fn newer(db: &mut Client, f: &Filter, after_id: i64, limit: i64) -> Result<Vec<Event>> {
    let (clause, mut params) = where_clause(f);
    params.push(Box::new(after_id));
    let after = params.len();
    params.push(Box::new(limit));
    let sql = format!(
        "SELECT {COLUMNS} FROM log_events WHERE {clause} AND id > ${after} ORDER BY id ASC LIMIT ${}",
        params.len()
    );
    let refs: Vec<&(dyn ToSql + Sync)> = params.iter().map(|p| p.as_ref()).collect();
    Ok(db.query(&sql, &refs)?.iter().map(from_row).collect())
}

pub fn by_id(db: &mut Client, id: i64) -> Result<Option<Event>> {
    let sql = format!("SELECT {COLUMNS} FROM log_events WHERE id = $1");
    Ok(db.query_opt(&sql, &[&id])?.as_ref().map(from_row))
}

pub fn max_id(db: &mut Client) -> Result<i64> {
    Ok(db.query_one("SELECT coalesce(max(id), 0) FROM log_events", &[])?.get(0))
}

// ------------------------------------------------------------------------------------------- spool file

/// One spooled event, as written by backend/core/eventlog.py or start.ps1 / stop.ps1.
pub fn parse_spool_line(line: &str) -> Option<Event> {
    let line = line.trim().trim_start_matches('\u{feff}');
    if line.is_empty() {
        return None;
    }
    let v: Value = serde_json::from_str(line).ok()?;
    let at = DateTime::parse_from_rfc3339(v.get("at")?.as_str()?).ok()?.with_timezone(&Utc);
    let level = v.get("level").and_then(Value::as_str).unwrap_or("info").to_lowercase();
    let int = |key: &str| v.get(key).and_then(Value::as_i64).map(|n| n as i32);
    Some(Event {
        id: None,
        at,
        level_no: v
            .get("level_no")
            .and_then(Value::as_i64)
            .map(|n| n as i16)
            .unwrap_or_else(|| level_no(&level).unwrap_or(20)),
        level,
        component: v.get("component").and_then(Value::as_str).unwrap_or("app").to_string(),
        message: v.get("message").and_then(Value::as_str).unwrap_or("").to_string(),
        process: v.get("process").and_then(Value::as_str).map(str::to_string),
        pid: int("pid"),
        run_id: int("run_id"),
        order_id: int("order_id"),
        match_id: int("match_id"),
        bet_id: int("bet_id"),
        context: v.get("context").filter(|c| !c.is_null()).cloned(),
        exception: v.get("exception").and_then(Value::as_str).map(str::to_string),
    })
}

pub fn spooled(path: &Path) -> Vec<Event> {
    fs::read_to_string(path)
        .map(|text| text.lines().filter_map(parse_spool_line).collect())
        .unwrap_or_default()
}

/// The same filter, applied in memory (for spooled events).
pub fn matches(f: &Filter, e: &Event) -> bool {
    if f.min_level.is_some_and(|l| e.level_no < l)
        || (!f.components.is_empty() && !f.components.contains(&e.component))
        || f.since.is_some_and(|s| e.at < s)
        || f.until.is_some_and(|u| e.at > u)
        || (f.run_id.is_some() && f.run_id != e.run_id)
        || (f.order_id.is_some() && f.order_id != e.order_id)
        || (f.match_id.is_some() && f.match_id != e.match_id)
    {
        return false;
    }
    match &f.text {
        None => true,
        Some(t) => {
            // like the SQL: the message or the traceback, each on its own
            let fields = [e.message.as_str(), e.exception.as_deref().unwrap_or("")];
            if f.regex {
                regex::RegexBuilder::new(t)
                    .case_insensitive(true)
                    .build()
                    .map(|r| fields.iter().any(|h| r.is_match(h)))
                    .unwrap_or(false)
            } else {
                let t = t.to_lowercase();
                fields.iter().any(|h| h.to_lowercase().contains(&t))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::TimeZone;

    fn now() -> DateTime<Utc> {
        Utc.with_ymd_and_hms(2026, 12, 5, 12, 0, 0).unwrap()
    }

    #[test]
    fn relative_times() {
        assert_eq!(parse_when("2h", now()).unwrap(), Utc.with_ymd_and_hms(2026, 12, 5, 10, 0, 0).unwrap());
        assert_eq!(parse_when("30m", now()).unwrap(), Utc.with_ymd_and_hms(2026, 12, 5, 11, 30, 0).unwrap());
        assert_eq!(parse_when("1d", now()).unwrap(), Utc.with_ymd_and_hms(2026, 12, 4, 12, 0, 0).unwrap());
        assert_eq!(parse_when("90s", now()).unwrap(), Utc.with_ymd_and_hms(2026, 12, 5, 11, 58, 30).unwrap());
        assert_eq!(parse_when("1.5h", now()).unwrap(), Utc.with_ymd_and_hms(2026, 12, 5, 10, 30, 0).unwrap());
    }

    #[test]
    fn absolute_times() {
        assert_eq!(
            parse_when("2026-12-05T09:00:00Z", now()).unwrap(),
            Utc.with_ymd_and_hms(2026, 12, 5, 9, 0, 0).unwrap()
        );
        assert!(parse_when("2026-12-05 09:00", now()).is_ok());
        assert!(parse_when("2026-12-05", now()).is_ok());
        assert!(parse_when("yesterday-ish", now()).is_err());
    }

    #[test]
    fn levels() {
        assert_eq!(level_no("warn").unwrap(), 30);
        assert_eq!(level_no("ERROR").unwrap(), 40);
        assert!(level_no("loud").is_err());
    }

    #[test]
    fn where_clause_numbers_its_parameters() {
        let f = Filter {
            min_level: Some(40),
            components: vec!["stake".into()],
            text: Some("timeout".into()),
            run_id: Some(3),
            ..Default::default()
        };
        let (sql, params) = where_clause(&f);
        assert_eq!(params.len(), 4);
        assert!(sql.contains("level_no >= $1"));
        assert!(sql.contains("component = ANY($2)"));
        assert!(sql.contains("run_id = $3"));
        assert!(sql.contains("message ILIKE $4 OR coalesce(exception, '') ILIKE $4"));
        assert_eq!(where_clause(&Filter::default()).0, "true");
    }

    #[test]
    fn spool_lines_from_python_and_powershell() {
        let py = r#"{"at": "2026-12-05T10:00:00+00:00", "level": "error", "level_no": 40, "component": "automation", "message": "boom", "run_id": 7, "exception": "Traceback..."}"#;
        let e = parse_spool_line(py).unwrap();
        assert_eq!((e.level_no, e.component.as_str(), e.run_id), (40, "automation", Some(7)));
        assert!(e.id.is_none());
        let ps = "\u{feff}{\"at\":\"2026-12-05T11:00:00.123+01:00\",\"level\":\"warning\",\"component\":\"startup\",\"message\":\"Docker slow\",\"process\":\"start.ps1\"}";
        let e = parse_spool_line(ps).unwrap();
        assert_eq!((e.level_no, e.at), (30, Utc.with_ymd_and_hms(2026, 12, 5, 10, 0, 0).unwrap() + Duration::milliseconds(123)));
        assert!(parse_spool_line("not json").is_none());
        assert!(parse_spool_line("").is_none());
    }

    #[test]
    fn in_memory_filter_matches_the_sql_one() {
        let e = Event { level_no: 30, component: "startup".into(), message: "Docker is slow".into(), at: now(), ..Default::default() };
        assert!(matches(&Filter::default(), &e));
        assert!(matches(&Filter { min_level: Some(30), text: Some("docker".into()), ..Default::default() }, &e));
        assert!(!matches(&Filter { min_level: Some(40), ..Default::default() }, &e));
        assert!(!matches(&Filter { components: vec!["api".into()], ..Default::default() }, &e));
        assert!(matches(&Filter { text: Some("^docker.*slow$".into()), regex: true, ..Default::default() }, &e));
        assert!(!matches(&Filter { since: Some(now() + Duration::seconds(1)), ..Default::default() }, &e));
    }
}
