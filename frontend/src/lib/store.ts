import { useSyncExternalStore } from "react";
import { backend, call } from "./backend";
import type { AgentStatus, AppInfo, Approval, Conversation, ImageStatus, LiveRun, Message, Mission, Project, View } from "./types";

export interface State {
  boot: "connecting" | "ready" | "error";
  bootError: string | null;
  info: AppInfo | null;
  view: View;
  agents: Record<string, AgentStatus>;
  image: ImageStatus | null;
  projects: Project[];
  projectId: string | null;
  conversations: Conversation[];
  conversationId: string | null;
  messages: Record<string, Message[]>;
  live: Record<string, LiveRun>;
  missions: Record<string, Mission>;
  approvals: Approval[];
  settings: Record<string, any>;
  loginOutput: Record<string, string[]>;
  toasts: { id: number; text: string; tone: "info" | "error" }[];
  panelOpen: boolean;
  gitTick: number;
}

const initial: State = {
  boot: "connecting",
  bootError: null,
  info: null,
  view: "chat",
  agents: {},
  image: null,
  projects: [],
  projectId: null,
  conversations: [],
  conversationId: null,
  messages: {},
  live: {},
  missions: {},
  approvals: [],
  settings: {},
  loginOutput: {},
  toasts: [],
  panelOpen: true,
  gitTick: 0,
};

let state: State = initial;
const listeners = new Set<() => void>();

export function getState() {
  return state;
}

export function setState(patch: Partial<State> | ((s: State) => Partial<State>)) {
  const p = typeof patch === "function" ? patch(state) : patch;
  state = { ...state, ...p };
  listeners.forEach((l) => l());
}

export function useStore<T>(selector: (s: State) => T): T {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => selector(state),
  );
}

let toastSeq = 0;
export function toast(text: string, tone: "info" | "error" = "info") {
  const id = ++toastSeq;
  setState((s) => ({ toasts: [...s.toasts, { id, text, tone }] }));
  window.setTimeout(() => setState((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })), tone === "error" ? 8000 : 4000);
}

/** Exécute une action et affiche l'erreur éventuelle. */
export async function act<T>(fn: () => Promise<T>, okText?: string): Promise<T | undefined> {
  try {
    const r = await fn();
    if (okText) toast(okText);
    return r;
  } catch (e: any) {
    toast(e?.message ?? String(e), "error");
    return undefined;
  }
}

// ---------------------------------------------------------------------------
// Chargements
// ---------------------------------------------------------------------------
export async function refreshAgents(refresh = false) {
  const [agents, image] = await Promise.all([call("agents.status", { refresh }), call("images.status")]);
  setState({ agents, image });
}

export async function refreshProjects() {
  setState({ projects: await call<Project[]>("projects.list") });
}

export async function refreshConversations() {
  setState({ conversations: await call<Conversation[]>("conversations.list") });
}

export async function refreshSettings() {
  setState({ settings: await call("settings.get") });
}

export async function openConversation(id: string | null) {
  setState({ conversationId: id, view: "chat" });
  if (!id) return;
  const conv = getState().conversations.find((c) => c.id === id);
  if (conv?.project_id) setState({ projectId: conv.project_id });
  const msgs = await call<Message[]>("conversations.messages", { conversation_id: id });
  setState((s) => ({ messages: { ...s.messages, [id]: msgs } }));
  const missionIds = [...new Set(msgs.map((m) => m.mission_id).filter(Boolean))] as string[];
  await Promise.all(missionIds.map(loadMission));
}

export async function loadMission(id: string) {
  const m = await call<Mission>("missions.get", { mission_id: id });
  setState((s) => ({ missions: { ...s.missions, [id]: m } }));
}

export async function newConversation(projectId: string | null) {
  const conv = await call<Conversation>("conversations.create", { project_id: projectId });
  await refreshConversations();
  await openConversation(conv.id);
  return conv;
}

// ---------------------------------------------------------------------------
// Événements temps réel
// ---------------------------------------------------------------------------
const missionReloads = new Map<string, number>();
function scheduleMissionReload(id: string) {
  window.clearTimeout(missionReloads.get(id));
  missionReloads.set(id, window.setTimeout(() => loadMission(id).catch(() => undefined), 120));
}

export function handleEvent(name: string, data: any) {
  switch (name) {
    case "app.ready":
      setState({ info: data });
      break;
    case "backend.exit":
      setState({ boot: "error", bootError: data.message });
      break;
    case "message.created": {
      const m = data as Message;
      setState((s) => {
        const list = s.messages[m.conversation_id];
        if (!list || list.some((x) => x.id === m.id)) return {};
        return { messages: { ...s.messages, [m.conversation_id]: [...list, m] } };
      });
      if (m.mission_id) scheduleMissionReload(m.mission_id);
      break;
    }
    case "conversation.created":
    case "conversation.updated":
      refreshConversations();
      break;
    case "run.started":
      setState((s) => ({ live: { ...s.live, [data.run_id]: { ...data, text: "", reasoning: "", steps: [], status: "running" } } }));
      refreshAgentsSoon();
      break;
    case "run.event": {
      const ev = data.event;
      setState((s) => {
        const run = s.live[data.run_id];
        if (!run) return {};
        const next = { ...run };
        if (ev.type === "text_delta") next.text += ev.text;
        else if (ev.type === "text") next.text = next.text && next.text.endsWith(ev.text) ? next.text : (next.text ? next.text + "\n\n" : "") + ev.text;
        else if (ev.type === "reasoning_delta") next.reasoning += ev.text;
        else if (ev.type === "reasoning") next.reasoning += (next.reasoning ? "\n" : "") + ev.text;
        else if (["tool", "command", "file_change", "warning", "error"].includes(ev.type)) next.steps = [...next.steps.slice(-60), ev];
        return { live: { ...s.live, [data.run_id]: next } };
      });
      if (ev.type === "file_change") setState((s) => ({ gitTick: s.gitTick + 1 }));
      break;
    }
    case "run.finished":
      setState((s) => {
        const live = { ...s.live };
        delete live[data.run_id];
        return { live, gitTick: s.gitTick + 1 };
      });
      refreshAgentsSoon();
      break;
    case "agents.quota":
      refreshAgentsSoon();
      break;
    case "mission.updated":
    case "tasks.updated":
      if (data.id || data.mission_id) scheduleMissionReload(data.id ?? data.mission_id);
      else Object.keys(getState().missions).forEach(scheduleMissionReload);
      setState((s) => ({ gitTick: s.gitTick + 1 }));
      break;
    case "approval.requested":
      setState((s) => ({ approvals: [...s.approvals, data] }));
      break;
    case "approval.decided":
      setState((s) => ({ approvals: s.approvals.filter((a) => a.id !== data.id) }));
      break;
    case "agent.login_output":
      setState((s) => ({ loginOutput: { ...s.loginOutput, [data.agent]: [...(s.loginOutput[data.agent] ?? []).slice(-40), data.line] } }));
      break;
    case "agent.login_finished":
      toast(data.exit_code === 0 ? "Connexion terminée." : `Connexion interrompue (code ${data.exit_code}).`, data.exit_code === 0 ? "info" : "error");
      refreshAgents(true);
      break;
    case "app.warning":
      toast(data.message, "error");
      break;
  }
}

let agentTimer: number | undefined;
function refreshAgentsSoon() {
  window.clearTimeout(agentTimer);
  agentTimer = window.setTimeout(() => refreshAgents(false).catch(() => undefined), 300);
}

export async function boot() {
  backend.onEvent(handleEvent);
  try {
    let info = await backend.readyInfo();
    for (let i = 0; !info && i < 200; i++) {
      // Le sidecar démarre : on attend l'événement app.ready (aucun délai fixe côté logique).
      await new Promise<void>((resolve) => {
        const stop = window.setTimeout(resolve, 100);
        const off = (n: string) => n === "app.ready" && (window.clearTimeout(stop), resolve());
        backend.onEvent(off);
      });
      info = getState().info ?? (await backend.readyInfo());
    }
    if (!info) throw new Error("Le backend ne répond pas.");
    setState({ info });
    await Promise.all([refreshProjects(), refreshConversations(), refreshSettings()]);
    setState({ boot: "ready", approvals: await call("approvals.pending") });
    applyTheme(getState().settings["ui.theme"]);
    refreshAgents(true).catch((e) => toast(e.message, "error"));
    const conv = getState().conversations[0];
    if (conv) openConversation(conv.id);
  } catch (e: any) {
    setState({ boot: "error", bootError: e?.message ?? String(e) });
  }
}

export function applyTheme(theme: string | undefined) {
  const t = theme === "light" || theme === "dark" ? theme : window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  document.documentElement.dataset.theme = t;
  if (theme === "light" || theme === "dark") document.documentElement.dataset.themeLocked = "1";
  else delete document.documentElement.dataset.themeLocked;
}
