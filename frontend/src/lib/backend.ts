/**
 * Couche de communication avec le backend d'orchestration.
 * L'interface ne parle jamais aux CLI : uniquement à ce RPC.
 *
 * - Application desktop : commande Tauri `rpc` + événements `backend-event`.
 * - Développement dans un navigateur : WebSocket local du backend
 *   (`npm run backend:dev`), même protocole.
 */

export type EventHandler = (name: string, data: any) => void;

export class RpcError extends Error {
  constructor(public code: string, message: string) {
    super(message);
  }
}

interface Transport {
  call(method: string, params?: Record<string, unknown>): Promise<any>;
  onEvent(handler: EventHandler): void;
  readyInfo(): Promise<any | null>;
  kind: "tauri" | "websocket";
}

export const isTauri = () => typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

class TauriTransport implements Transport {
  kind = "tauri" as const;
  private handlers: EventHandler[] = [];

  constructor() {
    import("@tauri-apps/api/event").then(({ listen }) => {
      listen<{ name: string; data: any }>("backend-event", (e) => this.handlers.forEach((h) => h(e.payload.name, e.payload.data)));
      listen<string>("backend-exit", (e) => this.handlers.forEach((h) => h("backend.exit", { message: e.payload })));
    });
  }

  async call(method: string, params: Record<string, unknown> = {}) {
    const { invoke } = await import("@tauri-apps/api/core");
    try {
      return await invoke("rpc", { method, params });
    } catch (err: any) {
      throw new RpcError(err?.code ?? "error", err?.message ?? String(err));
    }
  }

  onEvent(handler: EventHandler) {
    this.handlers.push(handler);
  }

  async readyInfo() {
    const { invoke } = await import("@tauri-apps/api/core");
    const st: any = await invoke("backend_state");
    if (st.exit) throw new RpcError("backend_down", st.exit);
    return st.ready;
  }
}

class WsTransport implements Transport {
  kind = "websocket" as const;
  private ws!: WebSocket;
  private seq = 0;
  private pending = new Map<number, { resolve: (v: any) => void; reject: (e: any) => void }>();
  private handlers: EventHandler[] = [];
  private info: any = null;
  private opened: Promise<void>;

  constructor(private url: string) {
    this.opened = this.connect();
  }

  private connect(): Promise<void> {
    return new Promise((resolve, reject) => {
      this.ws = new WebSocket(this.url);
      this.ws.onopen = () => resolve();
      this.ws.onerror = () => reject(new RpcError("backend_down", `Backend de développement injoignable (${this.url}). Lancez « npm run backend:dev ».`));
      this.ws.onclose = () => {
        this.pending.forEach((p) => p.reject(new RpcError("backend_down", "Connexion au backend perdue.")));
        this.pending.clear();
        this.handlers.forEach((h) => h("backend.exit", { message: "Connexion au backend perdue." }));
      };
      this.ws.onmessage = (ev) => {
        const msg = JSON.parse(ev.data);
        if (msg.event) {
          if (msg.event === "app.ready") this.info = msg.data;
          this.handlers.forEach((h) => h(msg.event, msg.data));
          return;
        }
        const p = this.pending.get(msg.id);
        if (!p) return;
        this.pending.delete(msg.id);
        if (msg.error) p.reject(new RpcError(msg.error.code, msg.error.message));
        else p.resolve(msg.result);
      };
    });
  }

  async call(method: string, params: Record<string, unknown> = {}) {
    await this.opened;
    const id = ++this.seq;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  onEvent(handler: EventHandler) {
    this.handlers.push(handler);
  }

  async readyInfo() {
    await this.opened;
    return this.info ?? (await this.call("app.info"));
  }
}

const DEV_WS = (import.meta.env.VITE_ASTRA_WS as string | undefined) ?? "ws://127.0.0.1:8765/?token=dev-local";

export const backend: Transport = isTauri() ? new TauriTransport() : new WsTransport(DEV_WS);

export const call = <T = any>(method: string, params?: Record<string, unknown>) => backend.call(method, params) as Promise<T>;

/** Sélecteur de dossier natif (desktop) ; en mode navigateur, saisie du chemin. */
export async function pickDirectory(title: string, defaultPath?: string): Promise<string | null> {
  if (isTauri()) {
    const { open } = await import("@tauri-apps/plugin-dialog");
    const res = await open({ directory: true, multiple: false, title, defaultPath });
    return typeof res === "string" ? res : null;
  }
  return window.prompt(`${title} (chemin absolu)`, defaultPath ?? "") || null;
}

export async function pickImages(): Promise<string[]> {
  if (isTauri()) {
    const { open } = await import("@tauri-apps/plugin-dialog");
    const res = await open({ multiple: true, filters: [{ name: "Images", extensions: ["png", "jpg", "jpeg", "webp"] }] });
    return Array.isArray(res) ? res : res ? [res] : [];
  }
  const p = window.prompt("Chemin absolu de l'image de référence");
  return p ? [p] : [];
}

export async function openExternal(url: string) {
  if (isTauri()) {
    const { openUrl } = await import("@tauri-apps/plugin-opener");
    await openUrl(url);
  } else window.open(url, "_blank", "noopener");
}

/** ChatGPT officiel (chatgpt.com) : fenêtre flottante dans l'app, onglet en mode navigateur. Connexion de l'utilisateur, jamais la nôtre. */
export async function openChatGPT() {
  if (isTauri()) {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("open_chatgpt");
  } else window.open("https://chatgpt.com/", "_blank", "noopener");
}

/** Copie dans le presse-papiers, avec repli pour les webviews qui refusent l'API asynchrone. */
export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  }
}

export async function revealPath(path: string) {
  if (isTauri()) {
    const { revealItemInDir } = await import("@tauri-apps/plugin-opener");
    await revealItemInDir(path);
  }
}

/** Confirmation native (les boîtes window.confirm ne sont pas garanties dans la webview). */
export async function confirmAsk(message: string): Promise<boolean> {
  if (isTauri()) {
    const { ask } = await import("@tauri-apps/plugin-dialog");
    return ask(message, { title: "ASTRA-OPUS TEAM", kind: "warning" });
  }
  return window.confirm(message);
}
