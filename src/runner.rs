use std::env;
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex};
use std::thread;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum EngineKind {
    RenPy,
    ChoiceScript,
}

impl EngineKind {
    pub fn label(self) -> &'static str {
        match self {
            EngineKind::RenPy => "Ren'Py (.vnpack v1)",
            EngineKind::ChoiceScript => "ChoiceScript (.vnpack v2)",
        }
    }
}

#[derive(Clone, Debug)]
pub struct ConvertRequest {
    pub engine: EngineKind,
    pub source_dir: PathBuf,
    pub out_path: PathBuf,
    pub renpy_gray: bool,
    pub renpy_strict: bool,
    pub renpy_disasm: bool,
    pub cs_embed_images: bool,
    pub cs_max_img_w: u16,
    pub cs_max_img_h: u16,
    pub cs_only_scenes: String,
}

#[derive(Clone, Debug)]
pub enum JobEvent {
    LogLine(String),
    Finished {
        ok: bool,
        code: i32,
        out_path: PathBuf,
    },
}

pub struct RunningHandle {
    pid: Arc<Mutex<Option<u32>>>,
}

impl RunningHandle {
    pub fn cancel(&self) {
        if let Ok(guard) = self.pid.lock() {
            if let Some(id) = *guard {
                let _ = Command::new("kill")
                    .args(["-TERM", &id.to_string()])
                    .status();
            }
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub enum PickerKind {
    SourceDir,
    SaveVnpack,
    OpenVnpack,
    CopyToSdDir,
}

#[derive(Clone, Debug)]
pub struct PickerResult {
    pub kind: PickerKind,
    pub path: Option<PathBuf>,
}

pub fn find_tools_root() -> PathBuf {
    if let Ok(dir) = env::var("VNPACK_TOOLS_DIR") {
        let p = PathBuf::from(dir);
        if p.join("vncc.py").exists() {
            return p;
        }
    }
    if let Ok(cwd) = env::current_dir() {
        for anc in cwd.ancestors() {
            if anc.join("vncc.py").exists() && anc.join("cs2/cscc2.py").exists() {
                return anc.to_path_buf();
            }
        }
    }
    if let Ok(exe) = env::current_exe() {
        for anc in exe.ancestors() {
            if anc.join("vncc.py").exists() && anc.join("cs2/cscc2.py").exists() {
                return anc.to_path_buf();
            }
        }
    }
    PathBuf::from("/home/yudi/dev/xteink-vn")
}

fn dir_has_ext(dir: &Path, exts: &[&str]) -> bool {
    let Ok(entries) = fs::read_dir(dir) else {
        return false;
    };
    for ent in entries.flatten() {
        let p = ent.path();
        if p.is_file() {
            if let Some(ext) = p.extension().and_then(|s| s.to_str()) {
                if exts.iter().any(|e| ext.eq_ignore_ascii_case(e)) {
                    return true;
                }
            }
        }
    }
    false
}

/// Detect whether a directory looks like a Ren'Py game or a ChoiceScript project.
pub fn detect_source(path: &Path) -> Option<(EngineKind, PathBuf)> {
    if !path.is_dir() {
        return None;
    }
    if path.join("startup.txt").is_file() {
        return Some((EngineKind::ChoiceScript, path.to_path_buf()));
    }
    if path.join("scenes").join("startup.txt").is_file() {
        return Some((EngineKind::ChoiceScript, path.join("scenes")));
    }
    let game_sub = path.join("game");
    if game_sub.is_dir() && dir_has_ext(&game_sub, &["rpy", "rpa"]) {
        return Some((EngineKind::RenPy, game_sub));
    }
    if dir_has_ext(path, &["rpy", "rpa"]) {
        return Some((EngineKind::RenPy, path.to_path_buf()));
    }
    if dir_has_ext(path, &["txt"]) {
        return Some((EngineKind::ChoiceScript, path.to_path_buf()));
    }
    None
}

pub fn suggest_output_path(source_dir: &Path) -> PathBuf {
    let name = source_dir
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("story");
    let effective = if name == "game" || name == "scenes" {
        source_dir
            .parent()
            .and_then(|p| p.file_name())
            .and_then(|s| s.to_str())
            .unwrap_or("story")
    } else {
        name
    };
    let parent = source_dir
        .parent()
        .unwrap_or_else(|| Path::new("/tmp"));
    parent.join(format!("{effective}.vnpack"))
}

pub fn start_conversion(
    tools_root: &Path,
    req: ConvertRequest,
    ctx: egui::Context,
    tx: Sender<JobEvent>,
) -> Result<RunningHandle, String> {
    let mut cmd = Command::new("python3");
    cmd.arg("-u");

    match req.engine {
        EngineKind::RenPy => {
            let script = tools_root.join("vncc.py");
            if !script.is_file() {
                return Err(format!("Missing converter: {}", script.display()));
            }
            cmd.arg(&script).arg(&req.source_dir).arg("-o").arg(&req.out_path);
            if req.renpy_gray {
                cmd.arg("--gray");
            }
            if req.renpy_strict {
                cmd.arg("--strict");
            }
            if req.renpy_disasm {
                let disasm = req.out_path.with_extension("disasm.txt");
                cmd.arg("--disasm").arg(disasm);
            }
        }
        EngineKind::ChoiceScript => {
            let script = tools_root.join("cs2").join("cscc2.py");
            if !script.is_file() {
                return Err(format!("Missing converter: {}", script.display()));
            }
            cmd.arg(&script)
                .arg(&req.source_dir)
                .arg("-o")
                .arg(&req.out_path);
            if !req.cs_embed_images {
                cmd.arg("--no-images");
            } else {
                cmd.arg("--max-img-w")
                    .arg(req.cs_max_img_w.to_string())
                    .arg("--max-img-h")
                    .arg(req.cs_max_img_h.to_string());
            }
            if !req.cs_only_scenes.trim().is_empty() {
                cmd.arg("--only").arg(req.cs_only_scenes.trim());
            }
        }
    }

    let summary_cmd = format!(
        "$ python3 {} ...",
        match req.engine {
            EngineKind::RenPy => "vncc.py",
            EngineKind::ChoiceScript => "cs2/cscc2.py",
        }
    );
    let _ = tx.send(JobEvent::LogLine(summary_cmd));

    cmd.stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("Failed to start python3: {e}"))?;

    let pid_holder = Arc::new(Mutex::new(Some(child.id())));
    let pid_for_wait = Arc::clone(&pid_holder);
    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let out_path = req.out_path.clone();

    thread::spawn(move || {
        let tx_out = tx.clone();
        let ctx_out = ctx.clone();
        let h_out = stdout.map(|s| {
            thread::spawn(move || {
                for line in BufReader::new(s).lines().map_while(Result::ok) {
                    let _ = tx_out.send(JobEvent::LogLine(line));
                    ctx_out.request_repaint();
                }
            })
        });

        let tx_err = tx.clone();
        let ctx_err = ctx.clone();
        let h_err = stderr.map(|s| {
            thread::spawn(move || {
                for line in BufReader::new(s).lines().map_while(Result::ok) {
                    let _ = tx_err.send(JobEvent::LogLine(format!("[err] {line}")));
                    ctx_err.request_repaint();
                }
            })
        });

        let status = child.wait();
        if let Ok(mut g) = pid_for_wait.lock() {
            *g = None;
        }
        if let Some(h) = h_out {
            let _ = h.join();
        }
        if let Some(h) = h_err {
            let _ = h.join();
        }
        let code = status.as_ref().ok().and_then(|s| s.code()).unwrap_or(-1);
        let ok = status.map(|s| s.success()).unwrap_or(false) && out_path.is_file();
        let _ = tx.send(JobEvent::Finished { ok, code, out_path });
        ctx.request_repaint();
    });

    Ok(RunningHandle { pid: pid_holder })
}

pub fn spawn_picker(
    kind: PickerKind,
    initial: Option<PathBuf>,
    ctx: egui::Context,
    tx: Sender<PickerResult>,
) {
    thread::spawn(move || {
        let mut cmd = Command::new("zenity");
        cmd.arg("--file-selection");
        match kind {
            PickerKind::SourceDir => {
                cmd.arg("--directory")
                    .arg("--title=Select Ren'Py or ChoiceScript Folder");
            }
            PickerKind::SaveVnpack => {
                cmd.arg("--save")
                    .arg("--confirm-overwrite")
                    .arg("--title=Save .vnpack Output")
                    .arg("--file-filter=VNPK packages (*.vnpack *.vnpack2) | *.vnpack *.vnpack2");
            }
            PickerKind::OpenVnpack => {
                cmd.arg("--title=Open .vnpack File")
                    .arg("--file-filter=VNPK packages (*.vnpack *.vnpack2) | *.vnpack *.vnpack2")
                    .arg("--file-filter=All files | *");
            }
            PickerKind::CopyToSdDir => {
                cmd.arg("--directory")
                    .arg("--title=Select SD Card / Destination Folder");
            }
        }
        if let Some(init) = initial {
            let arg = init.to_string_lossy().into_owned();
            if !arg.is_empty() {
                cmd.arg(format!("--filename={arg}"));
            }
        }
        let chosen = match cmd.output() {
            Ok(out) if out.status.success() => {
                let s = String::from_utf8_lossy(&out.stdout).trim().to_string();
                if s.is_empty() {
                    None
                } else {
                    Some(PathBuf::from(s))
                }
            }
            _ => None,
        };
        let _ = tx.send(PickerResult { kind, path: chosen });
        ctx.request_repaint();
    });
}

pub fn discover_sample_packs(tools_root: &Path) -> Vec<PathBuf> {
    let mut found = Vec::new();
    let dirs = [tools_root.to_path_buf(), PathBuf::from("/tmp/sim-sd")];
    for dir in dirs {
        if let Ok(rd) = fs::read_dir(&dir) {
            let mut items: Vec<PathBuf> = rd
                .flatten()
                .map(|e| e.path())
                .filter(|p| {
                    p.is_file()
                        && matches!(
                            p.extension().and_then(|s| s.to_str()),
                            Some("vnpack" | "vnpack2")
                        )
                })
                .collect();
            items.sort();
            found.extend(items);
        }
    }
    found
}
