use serde::{Deserialize, Serialize};
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command as ProcessCommand, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, SyncSender, TrySendError};
use std::sync::{Arc, Mutex, TryLockError};
use std::thread;
use std::time::{Duration, Instant};

const MAX_FRAME: usize = 65_536;
const POLL_INTERVAL: Duration = Duration::from_millis(350);
const SHUTDOWN_GRACE: Duration = Duration::from_secs(3);
const FORCE_EXIT_GRACE: Duration = Duration::from_millis(500);
const STATUS_FRAME: &[u8] = b"{\"op\":\"status\"}\n";
const STOP_FRAME: &[u8] = b"{\"op\":\"stop\"}\n";
const INVALID_REPLY: &str = "The bundled service returned an invalid response.";
const NOT_CONNECTED: &str = "The bundled service is no longer available.";

#[derive(Clone, Deserialize, PartialEq)]
pub struct Snapshot {
    pub name: String,
    pub advertised: bool,
    pub progress: Option<u8>,
    pub endpoints: Vec<Endpoint>,
    pub requests: Vec<Request>,
    pub devices: Vec<Device>,
    pub login: bool,
    pub login_available: bool,
    pub error: Option<String>,
}

#[derive(Clone, Deserialize, PartialEq)]
pub struct Endpoint {
    pub address: String,
    pub uri: String,
}

#[derive(Clone, Deserialize, PartialEq)]
pub struct Request {
    pub id: String,
    pub address: String,
    pub code: String,
}

#[derive(Clone, Deserialize, PartialEq)]
pub struct Device {
    pub id: String,
    pub address: String,
    pub paired_at: String,
}

#[derive(Clone)]
pub enum Command {
    Approve(String),
    Deny(String),
    Revoke(String),
    Login(bool),
}

#[derive(Serialize)]
#[serde(tag = "op", rename_all = "snake_case")]
enum Operation<'a> {
    Approve { id: &'a str },
    Deny { id: &'a str },
    Revoke { id: &'a str },
    Login { enabled: bool },
}

fn operation_frame(command: &Command) -> Result<Vec<u8>, String> {
    let operation = match command {
        Command::Approve(id) => Operation::Approve { id },
        Command::Deny(id) => Operation::Deny { id },
        Command::Revoke(id) => Operation::Revoke { id },
        Command::Login(enabled) => Operation::Login { enabled: *enabled },
    };
    match &operation {
        Operation::Approve { id } | Operation::Deny { id } | Operation::Revoke { id } => {
            if id.len() != 32
                || !id
                    .bytes()
                    .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
            {
                return Err("The bundled service provided an invalid device identifier.".into());
            }
        }
        Operation::Login { .. } => {}
    }
    let mut frame =
        serde_json::to_vec(&operation).map_err(|_| "Could not prepare the service command.")?;
    frame.push(b'\n');
    Ok(frame)
}

#[derive(Default)]
struct Status {
    latest: Option<Snapshot>,
    revision: u64,
    error: Option<&'static str>,
}

pub struct Bridge {
    child: Child,
    commands: Option<SyncSender<Vec<u8>>>,
    closing: Arc<AtomicBool>,
    status: Arc<Mutex<Status>>,
    seen_revision: u64,
}

pub fn service_path() -> Result<PathBuf, String> {
    let exe = std::env::current_exe()
        .and_then(fs::canonicalize)
        .map_err(|_| "Could not locate Mobile Slicer Helper.")?;
    bundled_service(&exe)
}

fn bundled_service(exe: &Path) -> Result<PathBuf, String> {
    let service = exe.with_file_name(if cfg!(windows) {
        "slicer-service.exe"
    } else {
        "slicer-service"
    });
    let metadata =
        fs::symlink_metadata(&service).map_err(|_| "The bundled slicer service was not found.")?;
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x0400;
        if metadata.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
            return Err("The bundled slicer service must be a regular file.".into());
        }
    }
    if !metadata.file_type().is_file() {
        return Err("The bundled slicer service must be a regular file.".into());
    }
    Ok(service)
}

fn spawn_piped(command: &mut ProcessCommand) -> Result<Child, String> {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| "Could not start the bundled slicer service.".into())
}

impl Bridge {
    pub fn start(ui_test: bool) -> Result<Self, String> {
        let service = service_path()?;
        let mut command = ProcessCommand::new(&service);
        command.arg(if ui_test {
            "--control-test"
        } else {
            "--control"
        });
        if let Some(directory) = service.parent() {
            command.current_dir(directory);
        }
        Self::attach(spawn_piped(&mut command)?)
    }

    fn attach(mut child: Child) -> Result<Self, String> {
        let (Some(input), Some(output)) = (child.stdin.take(), child.stdout.take()) else {
            terminate(&mut child);
            return Err("Could not connect to the bundled slicer service.".into());
        };
        let (commands, incoming) = mpsc::sync_channel(8);
        let status = Arc::new(Mutex::new(Status::default()));
        let closing = Arc::new(AtomicBool::new(false));
        let worker_status = Arc::clone(&status);
        let worker_closing = Arc::clone(&closing);
        let worker = thread::Builder::new()
            .name("slicer-service-control".into())
            .spawn(move || {
                let result = run_control(input, output, incoming, &worker_status, &worker_closing);
                if let Err(message) = result
                    && let Ok(mut status) = worker_status.lock()
                {
                    status.error = Some(message);
                }
            });
        if worker.is_err() {
            terminate(&mut child);
            return Err("Could not connect to the bundled slicer service.".into());
        }
        Ok(Self {
            child,
            commands: Some(commands),
            closing,
            status,
            seen_revision: 0,
        })
    }

    pub fn snapshot(&mut self) -> Result<Option<Snapshot>, String> {
        let status = match self.status.try_lock() {
            Ok(status) => status,
            Err(TryLockError::WouldBlock) => return Ok(None),
            Err(TryLockError::Poisoned(_)) => return Err(NOT_CONNECTED.into()),
        };
        if let Some(message) = status.error {
            let _ = self.child.try_wait();
            return Err(message.into());
        }
        if status.revision == self.seen_revision {
            return Ok(None);
        }
        self.seen_revision = status.revision;
        Ok(status.latest.clone())
    }

    pub fn send(&self, command: Command) -> Result<(), String> {
        let queue = self.commands.as_ref().ok_or(NOT_CONNECTED)?;
        match queue.try_send(operation_frame(&command)?) {
            Ok(()) => Ok(()),
            Err(TrySendError::Full(_)) => {
                Err("The bundled service is busy. Please try again.".into())
            }
            Err(TrySendError::Disconnected(_)) => Err(NOT_CONNECTED.into()),
        }
    }

    fn shutdown(&mut self) {
        self.closing.store(true, Ordering::Release);
        drop(self.commands.take());
        if !wait_for_exit(&mut self.child, SHUTDOWN_GRACE) {
            terminate(&mut self.child);
        }
    }
}

impl Drop for Bridge {
    fn drop(&mut self) {
        self.shutdown();
    }
}

fn wait_for_exit(child: &mut Child, grace: Duration) -> bool {
    let deadline = Instant::now() + grace;
    loop {
        match child.try_wait() {
            Ok(Some(_)) => return true,
            Err(_) => return false,
            Ok(None) => {}
        }
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return false;
        }
        thread::sleep(remaining.min(Duration::from_millis(10)));
    }
}

fn terminate(child: &mut Child) {
    let _ = child.kill();
    let _ = wait_for_exit(child, FORCE_EXIT_GRACE);
}

fn run_control(
    mut input: ChildStdin,
    output: ChildStdout,
    commands: Receiver<Vec<u8>>,
    status: &Mutex<Status>,
    closing: &AtomicBool,
) -> Result<(), &'static str> {
    let mut output = BufReader::new(output);
    let mut poll_at = Instant::now();
    loop {
        let command = commands.recv_timeout(poll_at.saturating_duration_since(Instant::now()));
        let frame = match (closing.load(Ordering::Acquire), &command) {
            (true, _) | (_, Err(RecvTimeoutError::Disconnected)) => {
                let _ = write_frame(&mut input, STOP_FRAME);
                return Ok(());
            }
            (false, Ok(frame)) => frame.as_slice(),
            (false, Err(RecvTimeoutError::Timeout)) => STATUS_FRAME,
        };
        let snapshot = exchange(&mut input, &mut output, frame)?;
        if command.is_err() {
            poll_at = Instant::now() + POLL_INTERVAL;
        }
        let mut status = status.lock().map_err(|_| NOT_CONNECTED)?;
        if status.latest.as_ref() != Some(&snapshot) {
            status.latest = Some(snapshot);
            status.revision = status.revision.wrapping_add(1);
        }
    }
}

fn write_frame(output: &mut impl Write, frame: &[u8]) -> Result<(), &'static str> {
    output
        .write_all(frame)
        .and_then(|()| output.flush())
        .map_err(|_| NOT_CONNECTED)
}

fn exchange(
    input: &mut impl Write,
    output: &mut impl BufRead,
    frame: &[u8],
) -> Result<Snapshot, &'static str> {
    write_frame(input, frame)?;
    read_snapshot(output)
}

fn read_snapshot(input: &mut impl BufRead) -> Result<Snapshot, &'static str> {
    let mut frame = Vec::new();
    input
        .take(MAX_FRAME as u64)
        .read_until(b'\n', &mut frame)
        .map_err(|_| NOT_CONNECTED)?;
    if frame.is_empty() {
        return Err(NOT_CONNECTED);
    }
    if frame.last() != Some(&b'\n') {
        return Err(INVALID_REPLY);
    }
    let snapshot: Snapshot = serde_json::from_slice(&frame).map_err(|_| INVALID_REPLY)?;
    if snapshot.progress.is_some_and(|value| value > 100)
        || !matches!(snapshot.error.as_deref(), None | Some("save" | "login"))
    {
        return Err(INVALID_REPLY);
    }
    Ok(snapshot)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{Value, json};
    use std::io::Cursor;

    const DEVICE_ID: &str = "00000000000000000000000000000000";
    const READY: &str = "synthetic-control-fixture-ready";

    fn fixture_snapshot(login: bool) -> Value {
        json!({
            "name": "Synthetic Helper",
            "advertised": false,
            "progress": null,
            "endpoints": [],
            "requests": [],
            "devices": [],
            "login": login,
            "login_available": true,
            "error": null,
        })
    }

    fn snapshot_frame(snapshot: &Value) -> Vec<u8> {
        let mut frame = serde_json::to_vec(snapshot).unwrap();
        frame.push(b'\n');
        frame
    }

    #[test]
    fn operations_serialize_as_one_typed_frame() {
        for (command, expected) in [
            (
                Command::Approve(DEVICE_ID.into()),
                json!({"op":"approve","id":DEVICE_ID}),
            ),
            (
                Command::Deny(DEVICE_ID.into()),
                json!({"op":"deny","id":DEVICE_ID}),
            ),
            (
                Command::Revoke(DEVICE_ID.into()),
                json!({"op":"revoke","id":DEVICE_ID}),
            ),
            (Command::Login(false), json!({"op":"login","enabled":false})),
        ] {
            let frame = operation_frame(&command).unwrap();
            assert_eq!(frame.last(), Some(&b'\n'));
            assert_eq!(serde_json::from_slice::<Value>(&frame).unwrap(), expected);
        }
        assert!(operation_frame(&Command::Approve("line\nbreak".into())).is_err());
    }

    #[test]
    fn snapshot_frames_are_bounded_and_complete() {
        let frame = snapshot_frame(&fixture_snapshot(false));
        let mut exact = frame[..frame.len() - 1].to_vec();
        exact.resize(MAX_FRAME - 1, b' ');
        exact.push(b'\n');
        assert!(read_snapshot(&mut Cursor::new(&exact)).is_ok());

        exact.insert(MAX_FRAME - 1, b' ');
        let mut oversized = Cursor::new(exact);
        assert_eq!(read_snapshot(&mut oversized).err(), Some(INVALID_REPLY));
        assert_eq!(oversized.position(), MAX_FRAME as u64);
        assert_eq!(
            read_snapshot(&mut Cursor::new(&frame[..frame.len() - 1])).err(),
            Some(INVALID_REPLY)
        );

        let mut invalid = fixture_snapshot(false);
        invalid["progress"] = json!(101);
        assert_eq!(
            read_snapshot(&mut Cursor::new(snapshot_frame(&invalid))).err(),
            Some(INVALID_REPLY)
        );
    }

    #[test]
    fn synthetic_control_fixture() {
        // Spawn the current Cargo test binary to run this isolated child on each platform.
        if std::env::var_os("MOBILE_SLICER_BRIDGE_TEST_FIXTURE").is_none() {
            return;
        }
        println!("{READY}");
        std::io::stdout().flush().unwrap();
        let mut login = false;
        for line in std::io::stdin().lock().lines() {
            let command: Value = serde_json::from_str(&line.unwrap()).unwrap();
            match command["op"].as_str().unwrap() {
                "status" => {}
                "login" => login = command["enabled"].as_bool().unwrap(),
                "stop" => std::process::exit(0),
                _ => std::process::exit(2),
            }
            let mut stdout = std::io::stdout().lock();
            stdout
                .write_all(&snapshot_frame(&fixture_snapshot(login)))
                .unwrap();
            stdout.flush().unwrap();
        }
        std::process::exit(2);
    }

    #[test]
    fn bridge_polls_and_stops_a_private_child() {
        let mut command = ProcessCommand::new(std::env::current_exe().unwrap());
        let fixture = format!(
            "{}::synthetic_control_fixture",
            module_path!().split_once("::").unwrap().1
        );
        command.args(["--exact", &fixture, "--nocapture"]);
        command.env("MOBILE_SLICER_BRIDGE_TEST_FIXTURE", "1");
        let mut child = spawn_piped(&mut command).unwrap();
        let mut stdout = BufReader::new(child.stdout.take().unwrap());
        let mut line = String::new();
        loop {
            line.clear();
            assert_ne!(stdout.read_line(&mut line).unwrap(), 0);
            if line.trim_end().ends_with(READY) {
                break;
            }
        }
        child.stdout = Some(stdout.into_inner());
        let mut bridge = Bridge::attach(child).unwrap();
        let initial = await_snapshot(&mut bridge);
        assert_eq!(initial.name, "Synthetic Helper");
        assert!(!initial.login);
        assert!(bridge.snapshot().unwrap().is_none());
        bridge.send(Command::Login(true)).unwrap();
        assert!(await_snapshot(&mut bridge).login);
        bridge.shutdown();
        assert!(bridge.child.try_wait().unwrap().unwrap().success());
    }

    fn await_snapshot(bridge: &mut Bridge) -> Snapshot {
        let deadline = Instant::now() + Duration::from_secs(2);
        loop {
            if let Some(snapshot) = bridge.snapshot().unwrap() {
                return snapshot;
            }
            assert!(
                Instant::now() < deadline,
                "Timed out waiting for fixture snapshot"
            );
            thread::sleep(Duration::from_millis(5));
        }
    }
}
