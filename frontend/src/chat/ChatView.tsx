import { useEffect, useMemo, useRef, useState } from "react";
import logo from "../assets/logo.png";
import { call } from "../lib/backend";
import { act, loadMission, newConversation, openConversation, setState, useStore } from "../lib/store";
import type { Message, Target } from "../lib/types";
import { AGENTS, AgentStateChip, Icon } from "../components/ui";
import { LiveRunView, MessageItem } from "./MessageItem";
import { MissionCard } from "./MissionCard";

export function ChatView() {
  const conversationId = useStore((s) => s.conversationId);
  const conversation = useStore((s) => s.conversations.find((c) => c.id === s.conversationId));
  const messages = useStore((s) => (s.conversationId ? s.messages[s.conversationId] : undefined));
  const live = useStore((s) => s.live);
  const missions = useStore((s) => s.missions);
  const projects = useStore((s) => s.projects);
  const projectId = useStore((s) => s.projectId);
  const panelOpen = useStore((s) => s.panelOpen);
  const project = projects.find((p) => p.id === (conversation?.project_id ?? projectId));
  const scroller = useRef<HTMLDivElement>(null);

  const liveRuns = Object.values(live).filter((r) => r.conversation_id === conversationId);
  const missionIds = useMemo(() => [...new Set((messages ?? []).map((m) => m.mission_id).filter(Boolean))] as string[], [messages]);

  useEffect(() => {
    const el = scroller.current;
    if (el && el.scrollHeight - el.scrollTop - el.clientHeight < 240) el.scrollTop = el.scrollHeight;
  });
  useEffect(() => {
    scroller.current?.scrollTo({ top: scroller.current.scrollHeight });
  }, [conversationId]);

  return (
    <main className="main">
      <div className="topbar drag">
        <div className="no-drag grow" style={{ minWidth: 0 }}>
          <div className="topbar-title">{conversation?.title ?? "ASTRA-OPUS TEAM"}</div>
          <div className="topbar-sub">{project ? `${project.name} · ${project.path}` : "Discussion libre, sans projet (les agents travaillent dans un dossier isolé)"}</div>
        </div>
        <button className="btn ghost icon no-drag" title="Panneau du projet" onClick={() => setState({ panelOpen: !panelOpen })}><Icon name="panel" /></button>
      </div>

      <div className="chat" ref={scroller}>
        {!conversationId ? <Welcome /> : (
          <div className="chat-inner">
            {(messages ?? []).length === 0 && liveRuns.length === 0 && <EmptyConversation />}
            {groupWithMissions(messages ?? [], missionIds).map((item) =>
              item.type === "msg" ? <MessageItem key={item.m.id} m={item.m} /> : missions[item.id] ? <MissionCard key={`mc-${item.id}`} m={missions[item.id]} /> : null,
            )}
            {liveRuns.map((r) => <LiveRunView key={r.run_id} run={r} onStop={() => act(() => call("runs.cancel", { run_id: r.run_id }))} />)}
          </div>
        )}
      </div>
      {conversationId && <Composer conversationId={conversationId} projectId={project?.id ?? null} busy={liveRuns.some((r) => r.purpose === "chat")} />}
    </main>
  );
}

/** La carte d'une mission s'affiche juste après le message qui l'a lancée. */
function groupWithMissions(messages: Message[], missionIds: string[]) {
  const out: ({ type: "msg"; m: Message } | { type: "mission"; id: string })[] = [];
  const shown = new Set<string>();
  for (const m of messages) {
    out.push({ type: "msg", m });
    if (m.kind === "mission" && m.mission_id && !shown.has(m.mission_id)) {
      out.push({ type: "mission", id: m.mission_id });
      shown.add(m.mission_id);
    }
  }
  missionIds.filter((id) => !shown.has(id)).forEach((id) => out.push({ type: "mission", id }));
  return out;
}

function Composer({ conversationId, projectId, busy }: { conversationId: string; projectId: string | null; busy: boolean }) {
  const [text, setText] = useState("");
  const [target, setTarget] = useState<Target>("TEAM");
  const [mode, setMode] = useState<"chat" | "mission">("chat");
  const [develop, setDevelop] = useState(false);
  const area = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const el = area.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, 260) + "px";
  }, [text]);

  const send = async () => {
    const body = text.trim();
    if (!body) return;
    if (mode === "mission") {
      if (!projectId) return;
      const m = await act(() => call("missions.start", { project_id: projectId, objective: body, conversation_id: conversationId }), "Mission lancée : GPT commence l'analyse.");
      if (m) {
        setText("");
        await loadMission(m.id);
        await openConversation(conversationId);
      }
      return;
    }
    const ok = await act(() => call("chat.send", { conversation_id: conversationId, text: body, target, develop: develop && target !== "GPT_CODEX" }));
    if (ok) setText("");
  };

  return (
    <div className="composer-wrap">
      <div className="composer">
        <textarea ref={area} value={text} placeholder={mode === "mission" ? "Décrivez l'objectif de la mission. GPT l'analysera, Claude développera, GPT validera." : "Écrivez à l'équipe…  (Entrée pour envoyer, Maj+Entrée pour aller à la ligne)"}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); if (!busy) send(); } }} />
        <div className="composer-bar">
          <div className="seg">
            <button className={mode === "chat" ? "on" : ""} onClick={() => setMode("chat")}><Icon name="chat" size={13} /> Discussion</button>
            <button className={mode === "mission" ? "on" : ""} onClick={() => setMode("mission")} disabled={!projectId} title={projectId ? "" : "Une mission nécessite un projet"}><Icon name="rocket" size={13} /> Mission</button>
          </div>
          {mode === "chat" && (
            <div className="seg">
              {(["TEAM", "GPT_CODEX", "CLAUDE_CODE"] as Target[]).map((t) => (
                <button key={t} className={target === t ? "on" : ""} onClick={() => setTarget(t)}>
                  {t === "TEAM" ? "Équipe" : <><span className="dot" style={{ background: AGENTS[t].color }} />{AGENTS[t].name}</>}
                </button>
              ))}
            </div>
          )}
          {mode === "chat" && target !== "GPT_CODEX" && projectId && (
            <label className="check small" title="Claude peut modifier les fichiers du projet (permissions officielles de Claude Code)">
              <input type="checkbox" checked={develop} onChange={(e) => setDevelop(e.target.checked)} /> Claude peut modifier le projet
            </label>
          )}
          <span className="spacer" />
          {busy ? (
            <button className="btn sm" onClick={() => act(() => call("chat.stop", { conversation_id: conversationId }))}><Icon name="stop" size={12} /> Arrêter</button>
          ) : (
            <button className="btn primary sm" disabled={!text.trim() || (mode === "mission" && !projectId)} onClick={send}>
              {mode === "mission" ? "Lancer la mission" : "Envoyer"} <Icon name="send" size={13} />
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

function Welcome() {
  const agents = useStore((s) => s.agents);
  const image = useStore((s) => s.image);
  const projectId = useStore((s) => s.projectId);
  return (
    <div className="welcome">
      <img src={logo} alt="" style={{ width: 64, height: 64, borderRadius: 16 }} />
      <h1>Votre équipe d'agents est prête</h1>
      <p>GPT réfléchit et conçoit, Claude développe et rend compte, GPT Image crée les visuels. L'orchestrateur coordonne, versionne et garde la trace de tout.</p>
      <div className="team-strip">
        {(["GPT_CODEX", "CLAUDE_CODE"] as const).map((a) => (
          <div className="card" key={a}>
            <div className="row"><span className="dot" style={{ background: AGENTS[a].color }} /><b>{AGENTS[a].name}</b></div>
            <div className="muted small" style={{ margin: "2px 0 8px" }}>{AGENTS[a].role}</div>
            <AgentStateChip st={agents[a]} />
          </div>
        ))}
        <div className="card">
          <div className="row"><span className="dot" style={{ background: AGENTS.GPT_IMAGE.color }} /><b>GPT Image</b></div>
          <div className="muted small" style={{ margin: "2px 0 8px" }}>{AGENTS.GPT_IMAGE.role}</div>
          <span className={`chip ${image?.state === "ready" ? "ok" : "warn"}`}>{image?.state === "ready" ? "Configuré" : "Non configuré"}</span>
        </div>
      </div>
      <div className="row" style={{ justifyContent: "center", marginTop: 24 }}>
        <button className="btn primary" onClick={() => newConversation(projectId)}><Icon name="plus" /> Nouveau chat</button>
        <button className="btn" onClick={() => setState({ view: "team" })}><Icon name="team" /> Voir l'équipe</button>
      </div>
    </div>
  );
}

function EmptyConversation() {
  const conv = useStore((s) => s.conversations.find((c) => c.id === s.conversationId));
  return (
    <div className="empty" style={{ paddingTop: 60 }}>
      <b>Nouvelle conversation</b>
      <div style={{ marginTop: 6 }}>
        {conv?.project_id
          ? "Discutez avec GPT, Claude ou toute l'équipe, ou passez en mode « Mission » pour lancer le cycle complet analyse → développement → revue."
          : "Sans projet, les agents répondent sans accès à un dépôt. Choisissez un projet dans la barre latérale pour lancer des missions."}
      </div>
    </div>
  );
}
