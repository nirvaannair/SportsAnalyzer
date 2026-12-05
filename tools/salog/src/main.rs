//! salog: SportsAnalyzer's log in the terminal. Every part of the app (API, automation, results, strategies,
//! Stake orders, the helper, training, patterns, scraper, collector, start-up) writes to the log_events table;
//! salog follows, filters and summarises it. Settings: [logs] in config/settings.toml.

mod config;
mod events;
mod output;
mod summary;

use anyhow::{Context, Result};
use chrono::Utc;
use clap::{Args, Parser, Subcommand};
use colored::Colorize;
use events::Filter;
use std::time::Duration;

#[derive(Parser)]
#[command(name = "salog", version, about = "SportsAnalyzer's log: follow, filter and summarise every event",
          after_help = "Examples:\n  salog follow                     everything, live\n  salog errors --since 1d          errors of the last day, with tracebacks\n  salog -c stake,helper --since 2h  Stake orders and the helper\n  salog -g timeout                 events mentioning \"timeout\"\n  salog -g 'order #\\d+' -r         a regular expression\n  salog --run 12 --tb              everything about training/pattern/scrape run 12\n  salog summary                    health: errors per part, automation steps, stalled things\n  salog show 1234                  one event in full")]
struct Cli {
    #[command(subcommand)]
    command: Option<Command>,
    #[command(flatten)]
    filter: FilterArgs,
}

#[derive(Subcommand)]
enum Command {
    /// The latest events (the default)
    Tail,
    /// The latest events, then new ones as they happen (Ctrl+C to stop)
    Follow,
    /// Only errors, each with its traceback
    Errors,
    /// Health: errors per component, last success of every automation step, stalled things
    Summary,
    /// One event in full (details and traceback)
    Show { id: i64 },
    /// The components that have logged recently
    Components,
}

#[derive(Args, Clone)]
struct FilterArgs {
    /// Minimum level: debug, info, warning, error, critical
    #[arg(short, long, global = true)]
    level: Option<String>,
    /// Only these components, comma-separated (api, automation, results, strategies, stake, helper, training...)
    #[arg(short, long, global = true, value_delimiter = ',')]
    component: Vec<String>,
    /// From this long ago (2h, 30m, 1d) or this time (2026-12-05 10:00)
    #[arg(long, global = true)]
    since: Option<String>,
    /// Up to this time (same forms as --since)
    #[arg(long, global = true)]
    until: Option<String>,
    /// Text to look for in the message or traceback (case-insensitive)
    #[arg(short, long, global = true)]
    grep: Option<String>,
    /// Treat --grep as a regular expression
    #[arg(short, long, global = true)]
    regex: bool,
    /// Only events of this training / pattern / scrape run
    #[arg(long = "run", global = true)]
    run_id: Option<i32>,
    /// Only events of this Stake order
    #[arg(long = "order", global = true)]
    order_id: Option<i32>,
    /// Only events about this match
    #[arg(long = "match", global = true)]
    match_id: Option<i32>,
    /// How many events to show first (default: logs.cli.tail)
    #[arg(short = 'n', long, global = true)]
    lines: Option<i64>,
    /// Show tracebacks under errors
    #[arg(long, global = true)]
    tb: bool,
    /// One JSON object per line instead of coloured text
    #[arg(long, global = true)]
    json: bool,
    /// No colours
    #[arg(long, global = true)]
    no_color: bool,
    /// Running in the log window (start.ps1, the Logs page): set its title (logs.window.title) and show a banner
    #[arg(long, global = true, hide = true)]
    window: bool,
}

impl FilterArgs {
    fn build(&self, errors_only: bool) -> Result<Filter> {
        let now = Utc::now();
        if let (Some(pattern), true) = (&self.grep, self.regex) {
            regex::Regex::new(pattern).context("--grep is not a valid regular expression")?;
        }
        Ok(Filter {
            min_level: if errors_only {
                Some(events::level_no("error")?)
            } else {
                self.level.as_deref().map(events::level_no).transpose()?
            },
            components: self.component.iter().map(|c| c.trim().to_lowercase()).filter(|c| !c.is_empty()).collect(),
            since: self.since.as_deref().map(|s| events::parse_when(s, now)).transpose()?,
            until: self.until.as_deref().map(|s| events::parse_when(s, now)).transpose()?,
            text: self.grep.clone(),
            regex: self.regex,
            run_id: self.run_id,
            order_id: self.order_id,
            match_id: self.match_id,
        })
    }
}

fn emit(e: &events::Event, args: &FilterArgs, tracebacks: bool) {
    if args.json {
        println!("{}", output::json(e));
    } else {
        output::print(e, tracebacks);
    }
}

fn main() {
    if let Err(err) = run() {
        eprintln!("{} {err:#}", "salog:".red().bold());
        std::process::exit(1);
    }
}

fn run() -> Result<()> {
    let cli = Cli::parse();
    let args = cli.filter.clone();
    #[cfg(windows)]
    let _ = colored::control::set_virtual_terminal(true);
    if args.no_color || args.json {
        colored::control::set_override(false);
    }
    let root = config::find_root()?;
    let settings = config::Settings::load(&root)?;
    let command = cli.command.unwrap_or(Command::Tail);
    let errors_only = matches!(command, Command::Errors);
    let filter = args.build(errors_only)?;
    let tracebacks = args.tb || errors_only;
    let lines = args.lines.unwrap_or(settings.f64("logs.cli.tail")? as i64);
    let spool_path = root.join(settings.str("logs.spool_file")?);
    if args.window {
        let title = settings.str("logs.window.title")?;
        print!("]0;{title}");
        println!("{}", format!("{title}: every event from every part of SportsAnalyzer, live").bold());
        println!("{}", r"Other views: .\salog.ps1 summary | errors --since 1d | --help    (this window can be closed any time)".dimmed());
    }

    let connect = || -> Result<postgres::Client> {
        let url = config::database_url(&root)?;
        let mut cfg: postgres::Config = url.parse().context("SPORTSANALYZER_DB_URL in .env is not a valid address")?;
        cfg.connect_timeout(Duration::from_secs(settings.f64("logs.connect_timeout_seconds")? as u64));
        cfg.application_name("salog");
        cfg.connect(postgres::NoTls)
            .context("Can't reach the database (is Docker Desktop running? start it with .\\start.ps1)")
    };

    match command {
        Command::Summary => summary::run(&mut connect()?, &settings, &root),
        Command::Components => {
            let mut db = connect()?;
            for r in db.query(
                "SELECT component, count(*), max(at) FROM log_events GROUP BY component ORDER BY max(at) DESC",
                &[],
            )? {
                let (name, count, at): (String, i64, chrono::DateTime<Utc>) = (r.get(0), r.get(1), r.get(2));
                let minutes = (Utc::now() - at).num_seconds() as f64 / 60.0;
                println!(
                    "{} {} {}",
                    format!("{name:<14}").color(output::component_colour(&name)),
                    format!("{count:>8} events").dimmed(),
                    format!("last {}", output::ago(minutes)).dimmed()
                );
            }
            Ok(())
        }
        Command::Show { id } => {
            let mut db = connect()?;
            match events::by_id(&mut db, id)? {
                Some(e) if args.json => println!("{}", output::json(&e)),
                Some(e) => output::detail(&e),
                None => anyhow::bail!("No event #{id} (it may have been removed by retention)"),
            }
            Ok(())
        }
        Command::Tail | Command::Errors | Command::Follow => {
            let follow = matches!(command, Command::Follow);
            let mut db = match connect() {
                Ok(db) => Some(db),
                Err(err) => {
                    // The database is off: show what waits in the spool file (start.ps1 / stop.ps1 events).
                    eprintln!("{} {err:#}", "salog:".yellow().bold());
                    None
                }
            };
            let mut last_id = 0;
            if let Some(db) = db.as_mut() {
                for e in events::latest(db, &filter, lines)? {
                    last_id = last_id.max(e.id.unwrap_or(0));
                    emit(&e, &args, tracebacks);
                }
                if last_id == 0 {
                    last_id = events::max_id(db)?;
                }
            }
            let waiting: Vec<_> = events::spooled(&spool_path).into_iter().filter(|e| events::matches(&filter, e)).collect();
            for e in waiting.iter().skip(waiting.len().saturating_sub(lines as usize)) {
                emit(e, &args, tracebacks);
            }
            if !follow {
                return Ok(());
            }
            let poll = Duration::from_secs_f64(settings.f64("logs.cli.poll_seconds")?);
            let mut db = match db {
                Some(db) => db,
                None => {
                    // Following: wait for the database (start.ps1 may open this window while Docker starts).
                    eprintln!("{}", "salog: waiting for the database...".yellow());
                    loop {
                        std::thread::sleep(poll);
                        if let Ok(mut db) = connect() {
                            eprintln!("{}", "salog: connected".green());
                            for e in events::latest(&mut db, &filter, lines)? {
                                last_id = last_id.max(e.id.unwrap_or(0));
                                emit(&e, &args, tracebacks);
                            }
                            break db;
                        }
                    }
                }
            };
            if !args.json {
                eprintln!("{}", "── following new events (Ctrl+C to stop) ──".dimmed());
            }
            let page = settings.f64("logs.cli.page_limit")? as i64;
            loop {
                std::thread::sleep(poll);
                match events::newer(&mut db, &filter, last_id, page) {
                    Ok(batch) => {
                        for e in batch {
                            last_id = last_id.max(e.id.unwrap_or(0));
                            emit(&e, &args, tracebacks);
                        }
                    }
                    Err(err) => {
                        // Database restarted or Docker paused: say so once, then reconnect quietly.
                        eprintln!("{} {err:#}; reconnecting...", "salog:".yellow().bold());
                        loop {
                            std::thread::sleep(poll);
                            if let Ok(again) = connect() {
                                db = again;
                                eprintln!("{}", "salog: connected again".green());
                                break;
                            }
                        }
                    }
                }
            }
        }
    }
}
