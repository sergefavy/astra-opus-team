//! Coque desktop d'ASTRA-OPUS TEAM.
//!
//! Rôle unique : lancer le backend d'orchestration (sidecar Python empaqueté)
//! et relayer le JSON-RPC ligne par ligne entre l'interface et lui.
//! Aucune logique métier ici, aucun port réseau ouvert.

use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager, RunEvent, State};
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

#[tauri::command]
async fn rpc(state: State<'_, Shared>, method: String, params: Option<Value>) -> Result<Value, Value> {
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
async fn backend_state(state: State<'_, Shared>) -> Result<Value, String> {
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
async fn restart_backend(app: AppHandle, state: State<'_, Shared>) -> Result<(), String> {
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

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let backend: Shared = Arc::new(Backend::default());
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .manage(backend.clone())
        .invoke_handler(tauri::generate_handler![rpc, backend_state, restart_backend])
        .setup(move |app| {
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
