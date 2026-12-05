//! `salog summary`: errors per component, the last success of every automation step, and what looks stalled.
//! The same checks as backend/core/logstore.py `summary` (the Logs page's health strip).

use crate::config::Settings;
use crate::events;
use crate::output::{ago, component_colour};
use anyhow::Result;
use chrono::{DateTime, Duration, Utc};
use colored::Colorize;
use postgres::Client;
use serde_json::Value;
use std::net::{SocketAddr, TcpStream};
use std::path::Path;

#[derive(Debug, Clone, PartialEq)]
pub struct Problem {
    pub level: &'static str, // error | warning | info
    pub what: String,
    pub detail: String,
}

pub struct Step {
    pub step: String,
    pub component: String,
    pub last_ok: Option<DateTime<Utc>>,
    pub last_failed: Option<DateTime<Utc>>,
    pub last_error: Option<String>,
}

fn minutes(now: DateTime<Utc>, then: DateTime<Utc>) -> f64 {
    (now - then).num_seconds() as f64 / 60.0
}

/// Is the process still there? (the runs tables keep a pid; a restart or crash leaves them "running")
pub fn pid_alive(pid: Option<i32>) -> bool {
    let Some(pid) = pid else { return false };
    if cfg!(windows) {
        std::process::Command::new("tasklist")
            .args(["/FI", &format!("PID eq {pid}"), "/NH"])
            .output()
            .map(|o| String::from_utf8_lossy(&o.stdout).split_whitespace().any(|w| w == pid.to_string()))
            .unwrap_or(true) // can't tell: don't raise a false alarm
    } else {
        Path::new(&format!("/proc/{pid}")).exists()
    }
}

/// Problems from the automation steps' history (pure, so it can be tested without a database).
pub fn step_problems(steps: &[Step], now: DateTime<Utc>, stall_minutes: f64, cycle_minutes: f64) -> Vec<Problem> {
    let mut out = Vec::new();
    let cycle = steps.iter().find(|s| s.step == "cycle");
    let last_cycle = cycle.and_then(|c| c.last_ok.max(c.last_failed));
    match last_cycle {
        None => out.push(Problem {
            level: "warning",
            what: "automation".into(),
            detail: "No automation cycle recorded yet (the API may be off).".into(),
        }),
        Some(at) if minutes(now, at) > stall_minutes => out.push(Problem {
            level: "error",
            what: "automation".into(),
            detail: format!("No automation cycle for {:.0} min (expected every {cycle_minutes} min).", minutes(now, at)),
        }),
        _ => {}
    }
    for s in steps.iter().filter(|s| s.step != "cycle") {
        if let Some(failed) = s.last_failed {
            if s.last_ok.is_none_or(|ok| failed > ok) {
                out.push(Problem {
                    level: "error",
                    what: s.step.clone(),
                    detail: format!("Last {} step failed: {}", s.step, s.last_error.clone().unwrap_or_default()),
                });
            }
        }
    }
    out
}

pub fn run(db: &mut Client, settings: &Settings, root: &Path) -> Result<()> {
    let now = Utc::now();
    let hours = settings.f64("logs.summary_hours")?;
    let since = now - Duration::seconds((hours * 3600.0) as i64);
    let cycle_minutes = settings.f64("automation.cycle_minutes")?;
    let stall = settings.f64("logs.stall_cycles")? * cycle_minutes;

    // API up?
    let port = settings.f64("startup.api_port")? as u16;
    let api_up = TcpStream::connect_timeout(&SocketAddr::from(([127, 0, 0, 1], port)), std::time::Duration::from_secs(1)).is_ok();
    println!(
        "{}  API on port {port}: {}",
        "SportsAnalyzer".bold(),
        if api_up { "running".green().bold() } else { "off".red().bold() }
    );

    // Errors per component
    println!("\n{}", format!("Errors and warnings, last {hours} h").bold().underline());
    let rows = db.query(
        "SELECT component, count(*) FILTER (WHERE level_no >= 40), count(*) FILTER (WHERE level_no = 30), count(*),
                max(at) FILTER (WHERE level_no >= 40),
                (array_agg(message ORDER BY id DESC) FILTER (WHERE level_no >= 40))[1]
         FROM log_events WHERE at >= $1 GROUP BY component
         ORDER BY count(*) FILTER (WHERE level_no >= 40) DESC, component",
        &[&since],
    )?;
    if rows.is_empty() {
        println!("  {}", "no events".dimmed());
    }
    for r in &rows {
        let component: String = r.get(0);
        let (errors, warnings, total): (i64, i64, i64) = (r.get(1), r.get(2), r.get(3));
        let errors_text = format!("{errors:>4} errors");
        let errors_text = if errors > 0 { errors_text.red().bold() } else { errors_text.dimmed() };
        let warnings_text = format!("{warnings:>4} warnings");
        let warnings_text = if warnings > 0 { warnings_text.yellow() } else { warnings_text.dimmed() };
        print!(
            "  {} {errors_text} {warnings_text} {}",
            format!("{component:<12}").color(component_colour(&component)),
            format!("{total:>6} events").dimmed()
        );
        let last_at: Option<DateTime<Utc>> = r.get(4);
        let last: Option<String> = r.get(5);
        if let (Some(at), Some(msg)) = (last_at, last) {
            let msg: String = msg.chars().take(90).collect();
            print!("  {} {}", format!("last {}:", ago(minutes(now, at))).dimmed(), msg);
        }
        println!();
    }

    // Automation steps
    println!("\n{}", "Automation steps (last success / last failure)".bold().underline());
    let keep = now - Duration::days(settings.f64("logs.keep_days")? as i64);
    let steps: Vec<Step> = db
        .query(
            "SELECT context->>'step', max(component),
                    max(at) FILTER (WHERE context->>'ok' = 'true'),
                    max(at) FILTER (WHERE context->>'ok' = 'false'),
                    (array_agg(message ORDER BY id DESC) FILTER (WHERE context->>'ok' = 'false'))[1]
             FROM log_events WHERE at >= $1 AND context ? 'step' AND component <> 'startup'
             GROUP BY context->>'step' ORDER BY max(at) DESC",
            &[&keep],
        )?
        .iter()
        .map(|r| Step { step: r.get(0), component: r.get(1), last_ok: r.get(2), last_failed: r.get(3), last_error: r.get(4) })
        .collect();
    if steps.is_empty() {
        println!("  {}", "no automation steps recorded yet".dimmed());
    }
    for s in &steps {
        let ok = s.last_ok.map(|t| ago(minutes(now, t)).green().to_string()).unwrap_or_else(|| "never".red().to_string());
        let failed = s.last_failed.map(|t| format!("failed {}", ago(minutes(now, t))));
        let bad = s.last_failed.is_some_and(|f| s.last_ok.is_none_or(|o| f > o));
        println!(
            "  {} {:<12} {}",
            format!("{:<14}", s.step).color(component_colour(&s.component)),
            ok,
            failed.map(|f| if bad { f.red().bold().to_string() } else { f.dimmed().to_string() }).unwrap_or_default()
        );
    }

    // Problems
    let mut problems = step_problems(&steps, now, stall, cycle_minutes);
    for (table, label, alive) in [
        ("training_runs", "Training run", vec!["running"]),
        ("pattern_runs", "Pattern run", vec!["running"]),
        ("scrape_runs", "Scrape run", vec!["running", "loading"]),
    ] {
        let alive: Vec<String> = alive.into_iter().map(String::from).collect();
        for r in db.query(&format!("SELECT id, pid, status FROM {table} WHERE status = ANY($1)"), &[&alive])? {
            let (id, pid, status): (i32, Option<i32>, String) = (r.get(0), r.get(1), r.get(2));
            if !pid_alive(pid) {
                problems.push(Problem {
                    level: "error",
                    what: table.trim_end_matches('s').into(),
                    detail: format!(
                        "{label} #{id} is marked {status} but its process (pid {}) is gone.",
                        pid.map(|p| p.to_string()).unwrap_or_else(|| "?".into())
                    ),
                });
            }
        }
    }
    let stuck_before = now - Duration::minutes(settings.f64("logs.order_stuck_minutes")? as i64);
    for r in db.query(
        "SELECT id, approved_at FROM stake_orders WHERE status = 'approved' AND approved_at < $1 ORDER BY id",
        &[&stuck_before],
    )? {
        let (id, at): (i32, DateTime<Utc>) = (r.get(0), r.get(1));
        problems.push(Problem {
            level: "warning",
            what: "stake".into(),
            detail: format!(
                "Stake order #{id} approved {} but not sent (is Execution on and the helper connected?).",
                ago(minutes(now, at))
            ),
        });
    }
    let mut execution_on = false;
    let mut helper_seen: Option<DateTime<Utc>> = None;
    for r in db.query(
        "SELECT key, value FROM app_settings WHERE key IN ('stake_helper', 'stake_execution_enabled')",
        &[],
    )? {
        let (key, value): (String, Value) = (r.get(0), r.get(1));
        if key == "stake_execution_enabled" {
            execution_on = value.as_bool().unwrap_or(false);
        } else if let Some(seen) = value.get("last_seen").and_then(Value::as_str) {
            helper_seen = DateTime::parse_from_rfc3339(seen).ok().map(|d| d.with_timezone(&Utc));
        }
    }
    let silent = settings.f64("logs.helper_silent_minutes")?;
    if execution_on && helper_seen.is_none_or(|t| minutes(now, t) > silent) {
        problems.push(Problem {
            level: "warning",
            what: "helper".into(),
            detail: match helper_seen {
                Some(t) => format!("Execution is on but the Stake helper last called in {}.", ago(minutes(now, t))),
                None => "Execution is on but the Stake helper hasn't called in yet.".into(),
            },
        });
    }
    let waiting = events::spooled(&root.join(settings.str("logs.spool_file")?)).len();
    if waiting > 0 {
        problems.push(Problem {
            level: "info",
            what: "logs".into(),
            detail: format!("{waiting} events wait in the spool file (moved into the log when the API next writes)."),
        });
    }
    if !api_up {
        problems.push(Problem { level: "info", what: "api".into(), detail: "The API is off: run .\\start.ps1 to start the app.".into() });
    }

    println!("\n{}", "Problems".bold().underline());
    if problems.is_empty() {
        println!("  {}", "none: everything is running".green().bold());
    }
    for p in &problems {
        let tag = match p.level {
            "error" => "ERROR".red().bold(),
            "warning" => "WARN ".yellow().bold(),
            _ => "INFO ".cyan(),
        };
        println!("  {tag} {} {}", format!("{:<13}", p.what).bold(), p.detail);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::TimeZone;

    fn now() -> DateTime<Utc> {
        Utc.with_ymd_and_hms(2026, 12, 5, 12, 0, 0).unwrap()
    }

    fn step(name: &str, ok_min_ago: Option<i64>, failed_min_ago: Option<i64>) -> Step {
        Step {
            step: name.into(),
            component: name.into(),
            last_ok: ok_min_ago.map(|m| now() - Duration::minutes(m)),
            last_failed: failed_min_ago.map(|m| now() - Duration::minutes(m)),
            last_error: failed_min_ago.map(|_| "results step failed: Timeout".into()),
        }
    }

    #[test]
    fn a_fresh_cycle_and_healthy_steps_raise_nothing() {
        let steps = [step("cycle", Some(5), None), step("results", Some(5), Some(60))];
        assert!(step_problems(&steps, now(), 30.0, 15.0).is_empty());
    }

    #[test]
    fn a_stalled_cycle_is_an_error() {
        let p = step_problems(&[step("cycle", Some(45), None)], now(), 30.0, 15.0);
        assert_eq!(p.len(), 1);
        assert_eq!(p[0].level, "error");
        assert!(p[0].detail.contains("45 min"));
    }

    #[test]
    fn no_cycle_at_all_is_a_warning() {
        assert_eq!(step_problems(&[], now(), 30.0, 15.0)[0].level, "warning");
    }

    #[test]
    fn a_step_whose_last_run_failed_is_flagged() {
        let steps = [step("cycle", Some(1), None), step("results", Some(30), Some(1)), step("scraper", None, Some(3))];
        let p = step_problems(&steps, now(), 30.0, 15.0);
        assert_eq!(p.iter().map(|p| p.what.as_str()).collect::<Vec<_>>(), ["results", "scraper"]);
    }

    #[test]
    fn our_own_process_is_alive_and_nonsense_is_not() {
        assert!(pid_alive(Some(std::process::id() as i32)));
        assert!(!pid_alive(None));
    }
}
