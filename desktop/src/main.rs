#![cfg_attr(target_os = "windows", windows_subsystem = "windows")]

mod bridge;
mod ui;

use std::process::{Command, ExitCode};

fn valid_service_args(args: &[std::ffi::OsString]) -> bool {
    match args.first().and_then(|value| value.to_str()) {
        Some("--self-test") => args.len() == 1,
        Some("--headless") => args[1..].chunks(2).all(|pair| {
            pair.len() == 2
                && match pair[0].to_str() {
                    Some("--port") => pair[1]
                        .to_str()
                        .is_some_and(|port| port.parse::<u16>().is_ok()),
                    Some("--state-dir") => {
                        !pair[1].is_empty() && !pair[1].to_string_lossy().starts_with('-')
                    }
                    _ => false,
                }
        }),
        _ => false,
    }
}

fn run() -> Result<(), String> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let first = args.first().and_then(|value| value.to_str());
    match first {
        Some("--self-test" | "--headless") => {
            if !valid_service_args(&args) {
                return Err("Invalid service mode.".into());
            }
            let mut service = Command::new(bridge::service_path()?);
            service.args(args);
            #[cfg(unix)]
            {
                use std::os::unix::process::CommandExt;
                // Keep one PID so that a headless supervisor can stop the service.
                let _ = service.exec();
                Err("Could not start the bundled service.".into())
            }
            #[cfg(windows)]
            {
                use std::os::windows::process::CommandExt;
                let status = service
                    .creation_flags(0x0800_0000)
                    .status()
                    .map_err(|_| "Could not start the bundled service.")?;
                if !status.success() {
                    return Err("The bundled service failed.".into());
                }
                Ok(())
            }
        }
        None | Some("--ui-test" | "--background") if args.len() <= 1 => {
            let ui_test = first == Some("--ui-test");
            let background = first == Some("--background");
            let result = ui::run(bridge::Bridge::start(ui_test)?, background, ui_test);
            if ui_test && result.is_ok() {
                println!("Mobile Slicer Helper Rust UI test passed.");
            }
            result
        }
        _ => Err("Expected --background, --headless, --ui-test or --self-test.".into()),
    }
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            eprintln!("{message}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn restrict_service_modes() {
        let valid = |args: &[&str]| {
            super::valid_service_args(
                &args
                    .iter()
                    .map(std::ffi::OsString::from)
                    .collect::<Vec<_>>(),
            )
        };
        assert!(valid(&["--self-test"]));
        assert!(valid(&[
            "--headless",
            "--port",
            "8443",
            "--state-dir",
            "qa dir"
        ]));
        assert!(!valid(&["--self-test", "--payload", "other"]));
        assert!(!valid(&["--headless", "--worker"]));
        assert!(!valid(&["--headless", "--port", "80000"]));
        assert!(!valid(&["--headless", "--state-dir", "--control"]));
    }
}
