use std::fs::{self, OpenOptions};
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::{Manager, RunEvent};

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x08000000;

struct ManagedProcesses {
    pids: Arc<Mutex<Vec<u32>>>,
}

fn find_runtime_dir(app: &tauri::App) -> Option<PathBuf> {
    // 1. Check sibling "runtime" folder next to AIDB.exe (Portable / All-in-One)
    if let Ok(exe_path) = std::env::current_exe() {
        if let Some(exe_dir) = exe_path.parent() {
            let candidate = exe_dir.join("runtime");
            if candidate.join("aidb-orchestrator.jar").exists() {
                return Some(candidate);
            }
        }
    }
    // 2. Check Tauri bundled resource_dir/runtime (Installed All-in-One)
    if let Ok(res_dir) = app.path().resource_dir() {
        let candidate = res_dir.join("runtime");
        if candidate.join("aidb-orchestrator.jar").exists() {
            return Some(candidate);
        }
    }
    None
}

fn open_log_file(path: &Path) -> Option<std::fs::File> {
    OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
        .ok()
}

fn kill_process_tree(pid: u32) {
    #[cfg(target_os = "windows")]
    {
        let _ = Command::new("taskkill")
            .args(["/F", "/T", "/PID", &pid.to_string()])
            .creation_flags(CREATE_NO_WINDOW)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = Command::new("kill")
            .args(["-TERM", &pid.to_string()])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
}

fn start_all_in_one_runtime(runtime_dir: PathBuf, data_dir: PathBuf, pids: Arc<Mutex<Vec<u32>>>) {
    let logs_dir = data_dir.join("logs");
    let chroma_dir = data_dir.join("vanna_storage");
    let _ = fs::create_dir_all(&logs_dir);
    let _ = fs::create_dir_all(&chroma_dir);

    let java_exe = runtime_dir.join("jre").join("bin").join("java.exe");
    let jar_path = runtime_dir.join("aidb-orchestrator.jar");
    let worker_exe = runtime_dir.join("worker").join("aidb-worker.exe");
    let hf_cache_dir = runtime_dir.join("hf_cache");

    // 1. Start Java Orchestrator (with Embedded Redis + persistent H2 in AppData)
    if java_exe.exists() && jar_path.exists() {
        let h2_path = data_dir
            .join("aidb-system")
            .to_string_lossy()
            .replace('\\', "/");
        let jdbc_url = format!("jdbc:h2:file:{};DB_CLOSE_DELAY=-1", h2_path);

        let mut cmd = Command::new(&java_exe);
        cmd.current_dir(&data_dir)
            .args([
                "-Xms128m",
                "-Xmx512m",
                "-Dserver.port=8089",
                "-Daidb.redis.embedded=true",
                &format!("-Dspring.datasource.url={}", jdbc_url),
                "-Dspring.datasource.driverClassName=org.h2.Driver",
                "-Dspring.datasource.username=sa",
                "-Dspring.datasource.password=",
                "-Dspring.jpa.database-platform=org.hibernate.dialect.H2Dialect",
                "-Dspring.jpa.hibernate.ddl-auto=update",
                "-jar",
                &jar_path.to_string_lossy(),
            ]);

        #[cfg(target_os = "windows")]
        cmd.creation_flags(CREATE_NO_WINDOW);

        if let Some(log_out) = open_log_file(&logs_dir.join("orchestrator.log")) {
            if let Ok(log_err) = log_out.try_clone() {
                cmd.stdout(Stdio::from(log_out)).stderr(Stdio::from(log_err));
            }
        }

        if let Ok(child) = cmd.spawn() {
            if let Ok(mut guard) = pids.lock() {
                guard.push(child.id());
            }
        }
    }

    // 2. Wait for Embedded Redis (port 6379) then start Python Intelligence Worker
    if worker_exe.exists() {
        let pids_clone = Arc::clone(&pids);
        std::thread::spawn(move || {
            for _ in 0..45 {
                if TcpStream::connect("127.0.0.1:6379").is_ok() {
                    break;
                }
                std::thread::sleep(Duration::from_secs(1));
            }

            let mut cmd = Command::new(&worker_exe);
            if let Some(worker_dir) = worker_exe.parent() {
                cmd.current_dir(worker_dir);
            }
            cmd.env("PYTHONIOENCODING", "utf-8")
                .env("REDIS_HOST", "127.0.0.1")
                .env("REDIS_PORT", "6379")
                .env("CHROMA_PATH", chroma_dir.to_string_lossy().to_string())
                .env("DISABLE_LOCAL_TRANSLATOR", "false");

            if hf_cache_dir.exists() {
                cmd.env("HF_HOME", hf_cache_dir.to_string_lossy().to_string());
            }

            #[cfg(target_os = "windows")]
            cmd.creation_flags(CREATE_NO_WINDOW);

            if let Some(log_out) = open_log_file(&logs_dir.join("worker.log")) {
                if let Ok(log_err) = log_out.try_clone() {
                    cmd.stdout(Stdio::from(log_out)).stderr(Stdio::from(log_err));
                }
            }

            if let Ok(child) = cmd.spawn() {
                if let Ok(mut guard) = pids_clone.lock() {
                    guard.push(child.id());
                }
            }
        });
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let pids: Arc<Mutex<Vec<u32>>> = Arc::new(Mutex::new(Vec::new()));
    let pids_for_setup = Arc::clone(&pids);

    let app = tauri::Builder::default()
        .manage(ManagedProcesses {
            pids: Arc::clone(&pids),
        })
        .setup(move |app| {
            if cfg!(debug_assertions) {
                app.handle().plugin(
                    tauri_plugin_log::Builder::default()
                        .level(log::LevelFilter::Info)
                        .build(),
                )?;
            }

            // All-in-One mode activates automatically if a bundled "runtime/" folder is present
            if let Some(runtime_dir) = find_runtime_dir(app) {
                let data_dir = app
                    .path()
                    .app_local_data_dir()
                    .unwrap_or_else(|_| std::env::temp_dir().join("AIDB"));
                start_all_in_one_runtime(runtime_dir, data_dir, Arc::clone(&pids_for_setup));
            }

            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building tauri application");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            if let Some(state) = app_handle.try_state::<ManagedProcesses>() {
                if let Ok(guard) = state.pids.lock() {
                    for &pid in guard.iter() {
                        kill_process_tree(pid);
                    }
                }
            }
        }
    });
}
