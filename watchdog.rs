#![cfg_attr(windows, windows_subsystem = "windows")]
use std::{
    env,
    fs::{self, OpenOptions},
    io::{self, Write},
    path::Path,
    process::Command,
    thread::sleep,
    time::{Duration, Instant, SystemTime},
};

fn log(msg: &str) -> io::Result<()> {
    let mut f = OpenOptions::new()
        .create(true)
        .append(true)
        .open("watchdog.txt")?;
    writeln!(f, "{:?} {}", SystemTime::now(), msg)
}

fn main() -> io::Result<()> {
    let mut args = env::args_os().skip(1);
    let mut cmd = Command::new(args.next().unwrap());
    cmd.args(args);
    let stop = Path::new("STOP");
    let mut failures = 0;
    while !stop.exists() {
        let start = Instant::now();
        log("starting acquisition")?;
        let mut child = cmd.spawn()?;
        let mut seen = None;
        let mut last = start;
        let mut stopping = None;
        loop {
            if let Some(status) = child.try_wait()? {
                log(&format!("worker {status}"))?;
                if status.success() || status.code() == Some(42) || stop.exists() {
                    return Ok(());
                }
                break;
            }
            if stop.exists() {
                stopping.get_or_insert_with(Instant::now);
            }
            if let Ok(value) = fs::read("heartbeat") {
                if Some(&value) != seen.as_ref() {
                    seen = Some(value);
                    last = Instant::now();
                }
            }
            if last.elapsed().as_secs() >= 30
                || stopping.is_some_and(|s| s.elapsed().as_secs() >= 60)
            {
                child.kill()?;
                child.wait()?;
                log("timeout, worker terminated; incomplete segment")?;
                break;
            }
            sleep(Duration::from_millis(250));
        }
        if start.elapsed().as_secs() > 120 {
            failures = 0;
        }
        failures += 1;
        if failures > 5 {
            log("restart limit reached")?;
            return Err(io::Error::other("restart limit"));
        }
        log("gap, retry without target reset")?;
        sleep(Duration::from_secs(failures));
    }
    Ok(())
}
