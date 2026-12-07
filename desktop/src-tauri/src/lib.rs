//! Coque desktop d'ASTRA-OPUS TEAM.
//!
//! Rôle unique : lancer le backend d'orchestration (sidecar Python empaqueté)
//! et relayer le JSON-RPC ligne par ligne entre l'interface et lui.
//! Aucune logique métier ici, aucun port réseau ouvert.

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};
use tauri::image::Image;
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, RunEvent, State, WebviewUrl, WebviewWindow, WebviewWindowBuilder, Window, WindowEvent};
use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};
use tauri_plugin_shell::process::{CommandChild, CommandEvent};
use tauri_plugin_shell::ShellExt;
use tokio::sync::{oneshot, Mutex};

/// Délai maximal d'un appel RPC (une fusion peut attendre une autorisation de l'utilisateur).
const RPC_TIMEOUT: Duration = Duration::from_secs(3 * 3600);

#[derive(Default)]
struct Backend {
    child: Mutex<Option<CommandChild>>,
    pending: Mutex<HashMap<u64, oneshot::Sender<Value>>>,
    next_id: AtomicU64,
    ready: Mutex<Option<Value>>,
    exit: Mutex<Option<String>>,
}

type Shared = Arc<Backend>;

/// Seule l'interface d'Astra (fenêtre « main ») peut parler au backend ; la page ChatGPT, jamais.
fn only_main(window: &Window) -> Result<(), Value> {
    if window.label() == "main" {
        Ok(())
    } else {
        Err(json!({"code": "forbidden", "message": "Fenêtre non autorisée."}))
    }
}

#[tauri::command]
async fn rpc(window: Window, state: State<'_, Shared>, method: String, params: Option<Value>) -> Result<Value, Value> {
    only_main(&window)?;
    let id = state.next_id.fetch_add(1, Ordering::SeqCst) + 1;
    let (tx, rx) = oneshot::channel();
    state.pending.lock().await.insert(id, tx);
    let line = json!({ "id": id, "method": method, "params": params.unwrap_or(json!({})) }).to_string() + "\n";
    let written = {
        let mut guard = state.child.lock().await;
        match guard.as_mut() {
            None => Err(json!({"code": "backend_down", "message": "Le backend n'est pas démarré."})),
            Some(child) => child
                .write(line.as_bytes())
                .map_err(|e| json!({"code": "backend_down", "message": format!("Écriture vers le backend impossible : {e}")})),
        }
    };
    if let Err(err) = written {
        state.pending.lock().await.remove(&id);
        return Err(err);
    }
    let reply = match tokio::time::timeout(RPC_TIMEOUT, rx).await {
        Ok(Ok(reply)) => reply,
        Ok(Err(_)) => return Err(json!({"code": "backend_down", "message": "Le backend s'est arrêté."})),
        Err(_) => {
            state.pending.lock().await.remove(&id);
            return Err(json!({"code": "timeout", "message": "Le backend n'a pas répondu."}));
        }
    };
    if let Some(err) = reply.get("error") {
        return Err(err.clone());
    }
    Ok(reply.get("result").cloned().unwrap_or(Value::Null))
}

/// Infos du backend si déjà prêt (l'événement `app.ready` a pu partir avant l'abonnement de l'interface).
#[tauri::command]
async fn backend_state(window: Window, state: State<'_, Shared>) -> Result<Value, String> {
    only_main(&window).map_err(|e| e.to_string())?;
    Ok(json!({
        "ready": state.ready.lock().await.clone(),
        "exit": state.exit.lock().await.clone(),
    }))
}

/// Arrêt propre : le backend coupe lui-même ses agents (groupes de processus) puis se termine.
/// On ne force (kill) qu'au-delà du délai de grâce.
async fn stop_backend(state: &Shared, grace: Duration) {
    {
        let mut guard = state.child.lock().await;
        let Some(child) = guard.as_mut() else { return };
        let line = json!({ "id": 0, "method": "app.shutdown", "params": {} }).to_string() + "\n";
        if child.write(line.as_bytes()).is_err() {
            if let Some(child) = guard.take() {
                let _ = child.kill();
            }
            return;
        }
    }
    let deadline = tokio::time::Instant::now() + grace;
    while tokio::time::Instant::now() < deadline {
        if state.child.lock().await.is_none() {
            return; // `Terminated` reçu : arrêt propre terminé
        }
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    if let Some(child) = state.child.lock().await.take() {
        let _ = child.kill();
    }
}

#[tauri::command]
async fn restart_backend(window: Window, app: AppHandle, state: State<'_, Shared>) -> Result<(), String> {
    only_main(&window).map_err(|e| e.to_string())?;
    stop_backend(state.inner(), Duration::from_secs(8)).await;
    *state.ready.lock().await = None;
    *state.exit.lock().await = None;
    spawn_backend(&app, state.inner().clone()).await
}

async fn spawn_backend(app: &AppHandle, state: Shared) -> Result<(), String> {
    let shell = app.shell();
    // Développement : le backend tourne depuis les sources avec l'environnement virtuel.
    let dev_python = std::env::var("ASTRA_BACKEND_PYTHON").ok().or_else(|| {
        if cfg!(debug_assertions) {
            let base = concat!(env!("CARGO_MANIFEST_DIR"), "/../../backend");
            let py = if cfg!(windows) { format!("{base}/.venv/Scripts/python.exe") } else { format!("{base}/.venv/bin/python") };
            std::path::Path::new(&py).exists().then_some(py)
        } else {
            None
        }
    });
    let command = match dev_python {
        Some(py) => shell
            .command(py)
            .args(["-m", "astra_backend"])
            .current_dir(concat!(env!("CARGO_MANIFEST_DIR"), "/../../backend")),
        None => shell.sidecar("astra-backend").map_err(|e| format!("Sidecar introuvable : {e}"))?,
    };
    let (mut rx, child) = command.spawn().map_err(|e| format!("Lancement du backend impossible : {e}"))?;
    *state.child.lock().await = Some(child);

    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        while let Some(event) = rx.recv().await {
            match event {
                CommandEvent::Stdout(bytes) => handle_line(&app, &state, &bytes).await,
                CommandEvent::Stderr(bytes) => {
                    let text = String::from_utf8_lossy(&bytes).trim_end().to_string();
                    if !text.is_empty() {
                        eprintln!("[backend] {text}");
                        let _ = app.emit("backend-log", text);
                    }
                }
                CommandEvent::Terminated(payload) => {
                    let msg = format!("Le backend s'est arrêté (code {:?}).", payload.code);
                    *state.exit.lock().await = Some(msg.clone());
                    *state.child.lock().await = None;
                    for (_, tx) in state.pending.lock().await.drain() {
                        let _ = tx.send(json!({"error": {"code": "backend_down", "message": msg}}));
                    }
                    let _ = app.emit("backend-exit", msg);
                    break;
                }
                _ => {}
            }
        }
    });
    Ok(())
}

async fn handle_line(app: &AppHandle, state: &Shared, bytes: &[u8]) {
    let Ok(value) = serde_json::from_slice::<Value>(bytes) else {
        eprintln!("[backend] ligne non JSON : {}", String::from_utf8_lossy(bytes));
        return;
    };
    if let Some(name) = value.get("event").and_then(Value::as_str) {
        let data = value.get("data").cloned().unwrap_or(Value::Null);
        if name == "app.ready" {
            *state.ready.lock().await = Some(data.clone());
        }
        let _ = app.emit("backend-event", json!({ "name": name, "data": data }));
        return;
    }
    if let Some(id) = value.get("id").and_then(Value::as_u64) {
        if let Some(tx) = state.pending.lock().await.remove(&id) {
            let _ = tx.send(value);
        }
    }
}

// -- Fenêtres flottantes et barre de menus -------------------------------------------------

const MARGIN: f64 = 8.0;

/// Place la fenêtre sous l'icône de la barre de menus (macOS) ou au-dessus de la zone de notification (Windows).
/// Raccourci global d'ouverture, comme une palette : ⌃⌥A (Contrôle + Option + A ; Ctrl + Alt + A sous Windows).
/// Un appui affiche Astra au premier plan ; un second appui, Astra active, la masque.
const OPEN_SHORTCUT_LABEL: &str = "Ctrl+Alt+A";

fn open_shortcut() -> Shortcut {
    Shortcut::new(Some(Modifiers::CONTROL | Modifiers::ALT), letter_key('a'))
}

/// Touche physique qui produit `ch` sur le clavier actif. Les raccourcis globaux sont enregistrés par
/// position physique (QWERTY) : sur un clavier AZERTY, la touche marquée « A » est la position du Q.
#[cfg(target_os = "macos")]
fn letter_key(ch: char) -> Code {
    use std::sync::OnceLock;
    static RESOLVED: OnceLock<Code> = OnceLock::new();
    *RESOLVED.get_or_init(|| {
        let code = keyboard_layout::keycode_for(ch).and_then(code_from_mac_keycode);
        eprintln!("[astra] raccourci : lettre « {ch} » → touche {code:?} (disposition du clavier actif)");
        code.unwrap_or(Code::KeyA)
    })
}

#[cfg(not(target_os = "macos"))]
fn letter_key(_ch: char) -> Code {
    Code::KeyA // Windows : les raccourcis globaux suivent déjà la disposition (touches virtuelles)
}

/// Codes de touche macOS (positions ANSI) des lettres → `Code` du plugin.
#[cfg(target_os = "macos")]
fn code_from_mac_keycode(k: u16) -> Option<Code> {
    Some(match k {
        0 => Code::KeyA, 11 => Code::KeyB, 8 => Code::KeyC, 2 => Code::KeyD, 14 => Code::KeyE, 3 => Code::KeyF,
        5 => Code::KeyG, 4 => Code::KeyH, 34 => Code::KeyI, 38 => Code::KeyJ, 40 => Code::KeyK, 37 => Code::KeyL,
        46 => Code::KeyM, 45 => Code::KeyN, 31 => Code::KeyO, 35 => Code::KeyP, 12 => Code::KeyQ, 15 => Code::KeyR,
        1 => Code::KeyS, 17 => Code::KeyT, 32 => Code::KeyU, 9 => Code::KeyV, 13 => Code::KeyW, 7 => Code::KeyX,
        16 => Code::KeyY, 6 => Code::KeyZ, 41 => Code::Semicolon, 39 => Code::Quote, 43 => Code::Comma,
        47 => Code::Period, 44 => Code::Slash, 33 => Code::BracketLeft, 30 => Code::BracketRight,
        _ => return None,
    })
}

/// Lecture de la disposition du clavier (API Text Input Sources de macOS, à appeler sur le fil principal).
#[cfg(target_os = "macos")]
mod keyboard_layout {
    use std::ffi::c_void;

    #[link(name = "Carbon", kind = "framework")]
    extern "C" {
        fn TISCopyCurrentKeyboardLayoutInputSource() -> *mut c_void;
        fn TISGetInputSourceProperty(source: *mut c_void, key: *const c_void) -> *const c_void;
        static kTISPropertyUnicodeKeyLayoutData: *const c_void;
        fn LMGetKbdType() -> u8;
        fn UCKeyTranslate(
            layout: *const c_void, key_code: u16, key_action: u16, modifier_key_state: u32, keyboard_type: u32,
            key_translate_options: u32, dead_key_state: *mut u32, max_length: usize, actual_length: *mut usize,
            unicode_string: *mut u16,
        ) -> i32;
    }
    #[link(name = "CoreFoundation", kind = "framework")]
    extern "C" {
        fn CFDataGetBytePtr(data: *const c_void) -> *const u8;
        fn CFRelease(cf: *const c_void);
    }

    const KEY_ACTION_DOWN: u16 = 0;
    const NO_DEAD_KEYS: u32 = 1; // kUCKeyTranslateNoDeadKeysMask

    pub fn keycode_for(ch: char) -> Option<u16> {
        unsafe {
            let source = TISCopyCurrentKeyboardLayoutInputSource();
            if source.is_null() {
                return None;
            }
            let data = TISGetInputSourceProperty(source, kTISPropertyUnicodeKeyLayoutData);
            let mut found = None;
            if !data.is_null() {
                let layout = CFDataGetBytePtr(data) as *const c_void;
                let kbd = LMGetKbdType() as u32;
                for code in 0u16..128 {
                    let (mut dead, mut len, mut buf) = (0u32, 0usize, [0u16; 4]);
                    let status = UCKeyTranslate(layout, code, KEY_ACTION_DOWN, 0, kbd, NO_DEAD_KEYS, &mut dead, buf.len(), &mut len, buf.as_mut_ptr());
                    if status == 0 && len == 1 && char::from_u32(buf[0] as u32).map(|c| c.to_ascii_lowercase()) == Some(ch) {
                        found = Some(code);
                        break;
                    }
                }
            }
            CFRelease(source as *const c_void);
            found
        }
    }
}

/// « Toujours au premier plan » (menu de l'icône) : vaut pour Astra et pour la fenêtre ChatGPT.
static PINNED: AtomicBool = AtomicBool::new(true);

fn place_near(win: &WebviewWindow, rect: &tauri::Rect) {
    let mut scale = win.scale_factor().unwrap_or(1.0);
    let probe = rect.position.to_physical::<f64>(scale);
    // Écran de l'icône (plusieurs écrans : la fenêtre peut être restée sur un autre).
    let monitor = win.monitor_from_point(probe.x, probe.y).ok().flatten().or_else(|| win.current_monitor().ok().flatten());
    if let Some(m) = &monitor {
        scale = m.scale_factor();
    }
    let pos = rect.position.to_physical::<f64>(scale);
    let size = rect.size.to_physical::<f64>(scale);
    let Ok(outer) = win.outer_size() else { return };
    let (w, h) = (outer.width as f64, outer.height as f64);
    let mut x = pos.x + size.width / 2.0 - w / 2.0;
    let mut y = pos.y + size.height + 4.0 * scale;
    if let Some(m) = monitor {
        let (mx, my) = (m.position().x as f64, m.position().y as f64);
        let (mw, mh) = (m.size().width as f64, m.size().height as f64);
        if pos.y > my + mh / 2.0 {
            y = pos.y - h - 4.0 * scale; // zone de notification en bas (Windows)
        }
        x = x.min(mx + mw - w - MARGIN * scale).max(mx + MARGIN * scale);
        y = y.min(my + mh - h - MARGIN * scale).max(my);
    }
    let _ = win.set_position(tauri::PhysicalPosition::new(x, y));
}

/// Premier affichage : coin supérieur droit de l'écran, sous la barre de menus.
fn place_top_right(win: &WebviewWindow) {
    let Ok(Some(m)) = win.primary_monitor() else { return };
    let scale = m.scale_factor();
    let Ok(outer) = win.outer_size() else { return };
    let x = m.position().x as f64 + m.size().width as f64 - outer.width as f64 - 12.0 * scale;
    let y = m.position().y as f64 + 34.0 * scale;
    let _ = win.set_position(tauri::PhysicalPosition::new(x, y));
}

/// Affiche une fenêtre et active l'application (sans icône dans le Dock, macOS ne le fait pas tout seul).
fn show(app: &AppHandle, win: &WebviewWindow) {
    #[cfg(target_os = "macos")]
    let _ = app.show();
    #[cfg(not(target_os = "macos"))]
    let _ = app;
    let _ = win.show();
    let _ = win.unminimize();
    let _ = win.set_focus();
}

/// Masque Astra et rend le clavier à l'application d'avant (sauf si la fenêtre ChatGPT reste ouverte).
fn conceal(app: &AppHandle, win: &WebviewWindow) {
    let _ = win.hide();
    #[cfg(not(target_os = "macos"))]
    let _ = app;
    #[cfg(target_os = "macos")]
    {
        let chatgpt_open = app.get_webview_window("chatgpt").map(|w| w.is_visible().unwrap_or(false)).unwrap_or(false);
        if !chatgpt_open {
            let _ = app.hide();
        }
    }
}

static LAST_TOGGLE_MS: AtomicU64 = AtomicU64::new(0);

fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0)
}

/// Bascule sur la seule visibilité : « avoir le focus » n'est pas fiable pour une app de barre de menus
/// (fenêtre visible mais non clé → l'ancien test la réaffichait au lieu de la masquer, un appui sur deux).
fn toggle_main(app: &AppHandle, anchor: Option<&tauri::Rect>, source: &str) {
    let Some(win) = app.get_webview_window("main") else { return };
    let now = now_ms();
    let last = LAST_TOGGLE_MS.swap(now, Ordering::SeqCst);
    if now.saturating_sub(last) < 300 {
        eprintln!("[astra] {source} : appui doublé ignoré ({} ms)", now.saturating_sub(last));
        return;
    }
    let visible = win.is_visible().unwrap_or(false);
    if visible {
        conceal(app, &win);
    } else {
        if let Some(rect) = anchor {
            place_near(&win, rect);
        }
        show(app, &win);
    }
    eprintln!("[astra] {source} : {}", if visible { "masquée" } else { "affichée" });
    if !visible {
        // L'activation est asynchrone : on relève l'état un peu plus tard.
        let w = win.clone();
        let src = source.to_string();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(400));
            eprintln!("[astra] {src} : 0,4 s après → visible={}, clé={}", w.is_visible().unwrap_or(false), w.is_focused().unwrap_or(false));
        });
    }
}

#[tauri::command]
async fn hide_main(window: Window, app: AppHandle) -> Result<(), String> {
    only_main(&window).map_err(|e| e.to_string())?;
    if let Some(win) = app.get_webview_window("main") {
        conceal(&app, &win);
        eprintln!("[astra] clavier (Échap/⌘W) : masquée");
    }
    Ok(())
}

/// ChatGPT (site officiel, connexion de l'utilisateur) dans une fenêtre flottante à côté d'Astra.
/// La page n'a aucun accès au backend (voir `only_main`) ; l'application ne lit jamais ses cookies.
fn open_chatgpt_window(app: &AppHandle) -> Result<(), String> {
    if let Some(win) = app.get_webview_window("chatgpt") {
        show(app, &win);
        return Ok(());
    }
    let url = "https://chatgpt.com/".parse().map_err(|e| format!("{e}"))?;
    let win = WebviewWindowBuilder::new(app, "chatgpt", WebviewUrl::External(url))
        .title("ChatGPT — ASTRA-OPUS TEAM")
        .inner_size(560.0, 780.0)
        .min_inner_size(420.0, 500.0)
        .always_on_top(PINNED.load(Ordering::SeqCst))
        .visible_on_all_workspaces(true)
        .skip_taskbar(true)
        .visible(false)
        .build()
        .map_err(|e| format!("Fenêtre ChatGPT impossible : {e}"))?;
    if let (Some(main), Ok(size)) = (app.get_webview_window("main"), win.outer_size()) {
        if let (Ok(pos), Ok(Some(m))) = (main.outer_position(), main.current_monitor()) {
            let scale = m.scale_factor();
            let x = (pos.x as f64 - size.width as f64 - 10.0 * scale).max(m.position().x as f64 + MARGIN * scale);
            let _ = win.set_position(tauri::PhysicalPosition::new(x, pos.y as f64));
        }
    }
    show(app, &win);
    Ok(())
}

#[tauri::command]
async fn open_chatgpt(window: Window, app: AppHandle) -> Result<(), String> {
    only_main(&window).map_err(|e| e.to_string())?;
    open_chatgpt_window(&app)
}

fn build_tray(app: &tauri::App) -> tauri::Result<()> {
    let handle = app.handle();
    let toggle = MenuItem::with_id(handle, "toggle", "Afficher / masquer Astra", true, Some(OPEN_SHORTCUT_LABEL))?;
    let pin = CheckMenuItem::with_id(handle, "pin", "Toujours au premier plan", true, true, None::<&str>)?;
    let chatgpt = MenuItem::with_id(handle, "chatgpt", "Ouvrir ChatGPT", true, None::<&str>)?;
    let quit = MenuItem::with_id(handle, "quit", "Quitter ASTRA-OPUS TEAM", true, None::<&str>)?;
    let menu = Menu::with_items(
        handle,
        &[&toggle, &pin, &PredefinedMenuItem::separator(handle)?, &chatgpt, &PredefinedMenuItem::separator(handle)?, &quit],
    )?;
    let pin_item = pin.clone();
    TrayIconBuilder::with_id("astra")
        .icon_templated(Image::from_bytes(include_bytes!("../icons/tray-template.png"))?)
        .tooltip("ASTRA-OPUS TEAM")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, rect, .. } = event {
                toggle_main(tray.app_handle(), Some(&rect), "icône");
            }
        })
        .on_menu_event(move |app, event| match event.id().as_ref() {
            "toggle" => toggle_main(app, None, "menu"),
            "pin" => {
                let on = pin_item.is_checked().unwrap_or(true);
                PINNED.store(on, Ordering::SeqCst);
                for label in ["main", "chatgpt"] {
                    if let Some(win) = app.get_webview_window(label) {
                        let _ = win.set_always_on_top(on);
                    }
                }
            }
            "chatgpt" => {
                let _ = open_chatgpt_window(app);
            }
            "quit" => app.exit(0),
            _ => {}
        })
        .build(app)?;
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let backend: Shared = Arc::new(Backend::default());
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(|app, shortcut, event| {
                    if event.state() == ShortcutState::Pressed && *shortcut == open_shortcut() {
                        toggle_main(app, None, "raccourci");
                    }
                })
                .build(),
        )
        .manage(backend.clone())
        .invoke_handler(tauri::generate_handler![rpc, backend_state, restart_backend, open_chatgpt, hide_main])
        .on_window_event(|window, event| {
            // Fermer la fenêtre principale la masque : l'application reste dans la barre de menus.
            if let WindowEvent::CloseRequested { api, .. } = event {
                if window.label() == "main" {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
        })
        .setup(move |app| {
            // Barre de menus seulement : ni Dock ni sélecteur d'applications.
            #[cfg(target_os = "macos")]
            app.set_activation_policy(tauri::ActivationPolicy::Accessory);
            build_tray(app)?;
            // Raccourci pris par une autre application : Astra reste accessible par l'icône.
            if let Err(err) = app.global_shortcut().register(open_shortcut()) {
                eprintln!("[astra] raccourci {OPEN_SHORTCUT_LABEL} indisponible : {err}");
            }
            if let Some(win) = app.get_webview_window("main") {
                place_top_right(&win);
                show(app.handle(), &win);
            }
            let handle = app.handle().clone();
            let state = backend.clone();
            tauri::async_runtime::spawn(async move {
                if let Err(err) = spawn_backend(&handle, state.clone()).await {
                    *state.exit.lock().await = Some(err.clone());
                    let _ = handle.emit("backend-exit", err);
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("erreur au démarrage d'ASTRA-OPUS TEAM");

    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            // Le backend arrête ses agents avant de partir ; kill seulement s'il ne répond plus.
            let state = handle.state::<Shared>().inner().clone();
            tauri::async_runtime::block_on(async move { stop_backend(&state, Duration::from_secs(8)).await });
        }
    });
}
