mod commands;
mod services;
mod utils;

use commands::{agent, cuda, session, system, system_prompt, window};
use services::backend_bundle::{expected_backend_path, resolve_bundled_backend};
use services::cuda_pack_downloader::CudaPackDownloadState;
use services::python_bridge::PythonBridge;
use services::python_process::{BackendCommand, PythonProcessManager};
use utils::config::AppConfig;
use utils::logger::setup_logger;

use tauri::{
    menu::{MenuBuilder, MenuItemBuilder},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    Emitter, Manager,
};
use tauri_plugin_global_shortcut::GlobalShortcutExt;

/// Set when the user asked for a REAL quit (the tray menu's Quit, or the close
/// dialog's "quit"). The window's close button otherwise asks the frontend /
/// hides to the tray, so this flag is what separates "the operator pressed X"
/// from "the operator chose Quit".
pub(crate) static EXPLICIT_QUIT: std::sync::atomic::AtomicBool =
    std::sync::atomic::AtomicBool::new(false);

/// Monotonic id of the newest `close-requested` emission. The fallback thread
/// captures its ticket and hides the window only when no newer acknowledgement
/// arrived — a stale fallback must not hide a window the user just reopened.
pub(crate) static CLOSE_TICKET: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

/// Highest ticket the frontend acknowledged (it answers as soon as its handler
/// runs, BEFORE showing the dialog, so the fallback cannot steal a dialog).
pub(crate) static CLOSE_ACKED: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    // Initialize tracing before Tauri starts (early init pattern).
    // This makes structured logging available during app bootstrap.
    let tracing_builder = setup_logger();

    // Load configuration and build the Python backend bridge.
    let config = AppConfig::from_env();
    let bridge = PythonBridge::new(
        config.python_backend_url.clone(),
        config.python_backend_timeout_secs,
    );

    tauri::Builder::default()
        .plugin(tracing_builder.build())
        // Desktop enhancement plugins
        // (tauri-plugin-shell removed — nothing used the frontend
        // shell API; the Python backend is spawned via std::process::Command
        // in services::python_process, so the generic allow-spawn/allow-execute
        // capability was pure attack surface)
        .plugin(tauri_plugin_notification::init())
        // Native folder picker for the project-directory chip (registered here,
        // granted in capabilities/default.json as dialog:allow-open only).
        .plugin(tauri_plugin_dialog::init())
        // The file tree's desktop-only actions: reveal a project file in the
        // OS file manager and open it with the system's default application.
        // Granted narrowly in capabilities/default.json (reveal + open-path
        // only, no open-url / no generic shell).
        .plugin(tauri_plugin_opener::init())
        // Restore size/position/maximized/visibility, but NEVER decorations:
        // `tauri.conf.json` sets `decorations: false` and TitleBar.vue draws the
        // only titlebar. The plugin's default StateFlags::all() persists
        // `decorated` (default true) into `.window-state.json` and calls
        // `set_decorations(state.decorated)` on restore, which overrides the
        // config on X11 (GTK then asks Openbox for server-side decorations,
        // producing a second titlebar above our own).
        .plugin(
            tauri_plugin_window_state::Builder::new()
                .with_state_flags(
                    tauri_plugin_window_state::StateFlags::all()
                        & !tauri_plugin_window_state::StateFlags::DECORATIONS,
                )
                .build(),
        )
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            // Focus the existing window when a second instance is launched.
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.set_focus();
            }
        }))
        .manage(config)
        .manage(bridge)
        .invoke_handler(tauri::generate_handler![
            // Agent
            agent::agent_chat,
            agent::agent_stop,
            // Session
            session::session_clear,
            session::session_history,
            // System Prompt
            system_prompt::system_prompt_read,
            system_prompt::system_prompt_read_template,
            system_prompt::system_prompt_write,
            system_prompt::system_prompt_update,
            // System
            system::system_info,
            system::system_health,
            // Optional CUDA pack (model settings tab; Linux only)
            cuda::cuda_support,
            cuda::cuda_pack_status,
            cuda::download_cuda_pack,
            cuda::remove_cuda_pack,
            cuda::restart_backend,
            // Window lifecycle (close-to-tray dialog / real quit)
            window::close_ack,
            window::quit_app,
        ])
        .setup(|app| {
            // ── System tray ──────────────────────────────────────
            let show_item = MenuItemBuilder::with_id("show", "Show").build(app)?;
            let hide_item = MenuItemBuilder::with_id("hide", "Hide").build(app)?;
            let quit_item = MenuItemBuilder::with_id("quit", "Quit").build(app)?;

            let tray_menu = MenuBuilder::new(app)
                .item(&show_item)
                .item(&hide_item)
                .separator()
                .item(&quit_item)
                .build()?;

            // The notification-area entry needs its OWN icon: tauri.conf.json's
            // icon array only feeds the window / executable, and the packaged
            // tree ships no icons/ folder. The default window icon is embedded
            // in the binary at build time, so this holds for the installer too.
            let mut tray_builder = TrayIconBuilder::new()
                .menu(&tray_menu)
                .tooltip("EMA AI Agent");
            if let Some(icon) = app.default_window_icon() {
                tray_builder = tray_builder.icon(icon.clone());
            }
            let _tray = tray_builder
                // Left-click restores the window — the standard habit for a
                // window the X button only hid.
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        if let Some(window) = tray.app_handle().get_webview_window("main") {
                            let _ = window.show();
                            let _ = window.set_focus();
                        }
                    }
                })
                .on_menu_event(|app: &tauri::AppHandle, event: tauri::menu::MenuEvent| {
                    match event.id().as_ref() {
                        "show" => {
                            if let Some(window) = app.get_webview_window("main") {
                                let _ = window.show();
                                let _ = window.set_focus();
                            }
                        }
                        "hide" => {
                            if let Some(window) = app.get_webview_window("main") {
                                let _ = window.hide();
                            }
                        }
                        "quit" => {
                            tracing::info!("Quit requested via tray menu");
                            // A real quit: the close interception below must
                            // let the window go instead of hiding it again.
                            EXPLICIT_QUIT.store(true, std::sync::atomic::Ordering::SeqCst);
                            app.exit(0);
                        }
                        _ => {}
                    }
                })
                .build(app)?;

            // ── Global shortcut (Alt+Space = toggle window) ──────
            let handle = app.handle().clone();
            app.handle()
                .plugin(
                    tauri_plugin_global_shortcut::Builder::new()
                        .with_handler(move |_app, _shortcut, event| {
                            if event.state == tauri_plugin_global_shortcut::ShortcutState::Pressed {
                                if let Some(window) = handle.get_webview_window("main") {
                                    if window.is_visible().unwrap_or(false) {
                                        let _ = window.hide();
                                    } else {
                                        let _ = window.show();
                                        let _ = window.set_focus();
                                    }
                                }
                            }
                        })
                        .build(),
                )?;

            // Register Alt+Space after plugin is initialized
            if let Ok(shortcut) = "Alt+Space".parse::<tauri_plugin_global_shortcut::Shortcut>() {
                if let Err(e) = app.global_shortcut().register(shortcut) {
                    tracing::error!(error = %e, "failed to register Alt+Space global shortcut");
                }
            }

            // ── Python backend process ─────
            // The writable app-data root the backend keeps everything in
            // (sessions, memory, logs, learned skills, .env). The bundle is
            // replaced by updates, so nothing of the user's may live there.
            let app_home = app
                .path()
                .app_data_dir()
                .unwrap_or_else(|_| std::path::PathBuf::from("."));
            if let Err(e) = std::fs::create_dir_all(&app_home) {
                // Sessions, memory, logs and .env all live here: subsequent
                // writes will fail too, so this is a startup-level error.
                tracing::error!(dir = %app_home.display(), error = %e, "Failed to create the app-data directory");
            }

            if cfg!(dev) {
                // Development run (`pnpm tauri dev`, or a plain `cargo build`):
                // the frozen backend is neither shipped nor started here — the
                // backend is the checkout's `python -m server`, started only with
                // the EMA_AUTO_START_BACKEND opt-in, so a dev run behaves exactly
                // as it always did.
                let project_root = std::env::var("EMA_PROJECT_ROOT").unwrap_or_else(|_| {
                    // Default: two levels up from src-tauri/
                    std::env::current_dir()
                        .ok()
                        .and_then(|p| p.parent().map(|pp| pp.to_path_buf()))
                        .map(|p| p.to_string_lossy().to_string())
                        .unwrap_or_else(|| ".".to_string())
                });
                let command = BackendCommand::Checkout {
                    python: std::env::var("EMA_PYTHON").unwrap_or_else(|_| "python".to_string()),
                    root: std::path::PathBuf::from(&project_root),
                };
                let process_mgr = PythonProcessManager::new(command, app_home.clone());
                let auto_start_requested = std::env::var("EMA_AUTO_START_BACKEND")
                    .map(|v| v == "true" || v == "1")
                    .unwrap_or(false);
                if auto_start_requested {
                    match process_mgr.start() {
                        Ok(true) => tracing::info!(
                            home = %app_home.display(),
                            "Checkout Python backend auto-started"
                        ),
                        Ok(false) => tracing::info!("Python backend already running"),
                        Err(e) => tracing::warn!("Failed to auto-start Python backend: {e}"),
                    }
                } else {
                    tracing::info!(
                        "Development build without EMA_AUTO_START_BACKEND — expecting an externally started backend on 127.0.0.1:8080"
                    );
                }
                app.manage(process_mgr);
            } else {
                // Packaged desktop app. The unified installer ships the backend
                // INSIDE the bundle (`resource_dir/sherry-backend/`). There is
                // no download fallback: a missing tree or a VERSION mismatch is
                // a broken install, logged here instead of fetched at runtime.
                let version = app.package_info().version.to_string();
                let cuda_pack_dir = Some(app_home.join(services::cuda_pack_downloader::PACK_DIR));
                app.manage(CudaPackDownloadState::default());

                match app.path().resource_dir().ok() {
                    Some(resource_dir) => {
                        let expected = expected_backend_path(&resource_dir);
                        let resolved = resolve_bundled_backend(&resource_dir, &version);
                        app.manage(PythonProcessManager::new(
                            BackendCommand::Packaged {
                                exe: resolved.clone().unwrap_or(expected),
                                cuda_pack_dir,
                            },
                            app_home.clone(),
                        ));
                        match resolved {
                            Some(exe) => {
                                tracing::info!(
                                    exe = %exe.display(),
                                    "Using the bundled Python backend"
                                );
                                if let Err(e) = app.state::<PythonProcessManager>().start() {
                                    // The packaged app cannot work without its
                                    // backend — this is fatal, not a warning.
                                    tracing::error!(error = %e, "Failed to start the bundled Python backend");
                                }
                            }
                            None => {
                                tracing::error!(
                                    version = %version,
                                    "Bundled Python backend is missing or has a mismatched VERSION; the installer is incomplete"
                                );
                            }
                        }
                    }
                    None => {
                        tracing::error!(
                            "Tauri resource directory is unavailable; the bundled Python backend cannot start"
                        );
                    }
                }
            }

            Ok(())
        })
        // Close behaviour: the X button never ends the process by default —
        // the frontend decides (remembered preference, or its "close to tray?"
        // dialog) and the fallback below only hides when nobody answers (the
        // webview is still booting / has no listener). The tray's Quit and the
        // dialog's "quit" set EXPLICIT_QUIT so this branch lets the close
        // through; `quit_app` also stops the backend via the RunEvent exit hook.
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                if window.label() != "main" {
                    return;
                }
                if EXPLICIT_QUIT.load(std::sync::atomic::Ordering::SeqCst) {
                    return;
                }
                api.prevent_close();
                let ticket = CLOSE_TICKET.fetch_add(1, std::sync::atomic::Ordering::SeqCst) + 1;
                if let Err(e) = window.emit("close-requested", ()) {
                    tracing::error!(error = %e, "close-requested emit failed; fallback hide will fire without user choice");
                }
                let handle = window.app_handle().clone();
                std::thread::spawn(move || {
                    std::thread::sleep(std::time::Duration::from_millis(1500));
                    if CLOSE_ACKED.load(std::sync::atomic::Ordering::SeqCst) < ticket {
                        if let Some(w) = handle.get_webview_window("main") {
                            let _ = w.hide();
                        }
                    }
                });
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app_handle, event| {
            // Explicit teardown: `App::run` with a callback is what makes the
            // process exit OBSERVABLE. Relying on `Drop` left an orphaned
            // backend after a forced/quit path that skipped graceful
            // destruction; stopping here is idempotent (stop() takes the
            // child), so both ExitRequested and Exit may call it.
            if matches!(
                event,
                tauri::RunEvent::ExitRequested { .. } | tauri::RunEvent::Exit
            ) {
                EXPLICIT_QUIT.store(true, std::sync::atomic::Ordering::SeqCst);
                if let Some(manager) = app_handle.try_state::<PythonProcessManager>() {
                    tracing::info!("Application exiting — stopping the Python backend");
                    manager.stop();
                }
            }
        });
}
