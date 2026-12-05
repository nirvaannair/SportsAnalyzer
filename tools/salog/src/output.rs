//! How events look in the terminal: one line each (local time, level, component, message, ids), tracebacks
//! indented below, colours by level and a stable colour per component.

use crate::events::Event;
use chrono::Local;
use colored::{Color, Colorize};

const COMPONENT_COLOURS: [Color; 8] = [
    Color::Cyan,
    Color::Magenta,
    Color::Blue,
    Color::BrightCyan,
    Color::BrightMagenta,
    Color::BrightBlue,
    Color::Green,
    Color::BrightGreen,
];

/// The same component always gets the same colour.
pub fn component_colour(component: &str) -> Color {
    let hash = component.bytes().fold(0u32, |h, b| h.wrapping_mul(31).wrapping_add(b as u32));
    COMPONENT_COLOURS[(hash as usize) % COMPONENT_COLOURS.len()]
}

pub fn level_label(e: &Event) -> colored::ColoredString {
    let text = format!("{:<5}", match e.level_no {
        n if n >= 50 => "CRIT",
        n if n >= 40 => "ERROR",
        n if n >= 30 => "WARN",
        n if n >= 20 => "INFO",
        _ => "DEBUG",
    });
    match e.level_no {
        n if n >= 50 => text.white().on_red().bold(),
        n if n >= 40 => text.red().bold(),
        n if n >= 30 => text.yellow().bold(),
        n if n >= 20 => text.green(),
        _ => text.dimmed(),
    }
}

/// `run #3  order #5  match #9  bet #2` for the ids an event carries.
pub fn ids(e: &Event) -> String {
    [("run", e.run_id), ("order", e.order_id), ("match", e.match_id), ("bet", e.bet_id)]
        .iter()
        .filter_map(|(name, id)| id.map(|v| format!("{name} #{v}")))
        .collect::<Vec<_>>()
        .join("  ")
}

pub fn line(e: &Event) -> String {
    let when = e.at.with_timezone(&Local).format("%m-%d %H:%M:%S").to_string();
    let message = if e.level_no >= 40 { e.message.bright_white().to_string() } else { e.message.clone() };
    let mut out = format!(
        "{} {} {} {}",
        when.dimmed(),
        level_label(e),
        format!("{:<11}", e.component).color(component_colour(&e.component)),
        message
    );
    let ids = ids(e);
    if !ids.is_empty() {
        out.push_str(&format!("  {}", ids.dimmed()));
    }
    if e.id.is_none() {
        out.push_str(&format!("  {}", "(waiting in spool)".dimmed().italic()));
    }
    if e.exception.is_some() {
        out.push_str(&format!("  {}", "[traceback]".red().dimmed()));
    }
    out
}

pub fn traceback(e: &Event) -> Option<String> {
    e.exception.as_ref().map(|tb| {
        tb.trim_end()
            .lines()
            .map(|l| {
                let text = format!("    │ {l}");
                if l.starts_with(char::is_alphabetic) { text.red().to_string() } else { text.dimmed().to_string() }
            })
            .collect::<Vec<_>>()
            .join("\n")
    })
}

pub fn print(e: &Event, with_traceback: bool) {
    println!("{}", line(e));
    if with_traceback {
        if let Some(tb) = traceback(e) {
            println!("{tb}");
        }
    }
}

/// Everything about one event (salog show).
pub fn detail(e: &Event) {
    println!("{}", line(e));
    let field = |name: &str, value: String| println!("  {:<10}{}", name.dimmed(), value);
    field("id", e.id.map(|i| i.to_string()).unwrap_or_else(|| "(spool)".into()));
    field("time", e.at.with_timezone(&Local).format("%Y-%m-%d %H:%M:%S%.3f %Z").to_string());
    field("level", e.level.clone());
    field("component", e.component.clone());
    if let Some(p) = &e.process {
        field("process", format!("{p}{}", e.pid.map(|n| format!(" (pid {n})")).unwrap_or_default()));
    }
    let ids = ids(e);
    if !ids.is_empty() {
        field("ids", ids);
    }
    if let Some(c) = &e.context {
        field("details", serde_json::to_string_pretty(c).unwrap_or_default().replace('\n', "\n            "));
    }
    if let Some(tb) = traceback(e) {
        println!("{tb}");
    }
}

pub fn json(e: &Event) -> String {
    serde_json::json!({
        "id": e.id, "at": e.at.to_rfc3339(), "level": e.level, "component": e.component, "message": e.message,
        "process": e.process, "pid": e.pid, "run_id": e.run_id, "order_id": e.order_id, "match_id": e.match_id,
        "bet_id": e.bet_id, "context": e.context, "exception": e.exception,
    })
    .to_string()
}

/// "4 min ago", "2 h ago", "3 d ago".
pub fn ago(minutes: f64) -> String {
    if minutes < 1.0 {
        "just now".into()
    } else if minutes < 120.0 {
        format!("{minutes:.0} min ago")
    } else if minutes < 48.0 * 60.0 {
        format!("{:.0} h ago", minutes / 60.0)
    } else {
        format!("{:.0} d ago", minutes / 1440.0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::{TimeZone, Utc};

    fn event() -> Event {
        Event {
            id: Some(1),
            at: Utc.with_ymd_and_hms(2026, 12, 5, 10, 0, 0).unwrap(),
            level: "error".into(),
            level_no: 40,
            component: "stake".into(),
            message: "Stake order #5 sent → failed".into(),
            order_id: Some(5),
            match_id: Some(9),
            exception: Some("Traceback (most recent call last):\n  File \"x.py\", line 1\nValueError: bad".into()),
            ..Default::default()
        }
    }

    #[test]
    fn a_line_has_level_component_message_and_ids() {
        colored::control::set_override(false);
        let text = line(&event());
        assert!(text.contains("ERROR"), "{text}");
        assert!(text.contains("stake"));
        assert!(text.contains("Stake order #5 sent → failed"));
        assert!(text.contains("order #5  match #9"));
        assert!(text.contains("[traceback]"));
        let tb = traceback(&event()).unwrap();
        assert_eq!(tb.lines().count(), 3);
        assert!(tb.contains("ValueError: bad"));
    }

    #[test]
    fn spooled_events_are_marked() {
        colored::control::set_override(false);
        let mut e = event();
        e.id = None;
        assert!(line(&e).contains("waiting in spool"));
    }

    #[test]
    fn component_colours_are_stable() {
        assert_eq!(component_colour("automation"), component_colour("automation"));
    }

    #[test]
    fn json_round_trips() {
        let v: serde_json::Value = serde_json::from_str(&json(&event())).unwrap();
        assert_eq!(v["order_id"], 5);
        assert_eq!(v["level"], "error");
    }

    #[test]
    fn ages() {
        assert_eq!(ago(0.2), "just now");
        assert_eq!(ago(45.0), "45 min ago");
        assert_eq!(ago(300.0), "5 h ago");
        assert_eq!(ago(4320.0), "3 d ago");
    }
}
