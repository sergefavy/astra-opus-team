import { useEffect, useState } from "react";
import { call } from "../lib/backend";
import { openConversation, useStore } from "../lib/store";
import type { AgentId } from "../lib/types";
import { AGENTS, Icon, Modal, time } from "../components/ui";

export function HistoryPage() {
  const conversations = useStore((s) => s.conversations);
  const projects = useStore((s) => s.projects);
  const [tab, setTab] = useState<"conversations" | "runs" | "audit">("conversations");
  const [runs, setRuns] = useState<any[]>([]);
  const [audit, setAudit] = useState<any[]>([]);
  const [events, setEvents] = useState<{ run: any; list: any[] } | null>(null);
  const [q, setQ] = useState("");

  useEffect(() => {
    if (tab === "runs") call("runs.list", { limit: 200 }).then(setRuns);
    if (tab === "audit") call("audit.list", { limit: 300 }).then(setAudit);
  }, [tab]);

  const pname = (id: string | null) => projects.find((p) => p.id === id)?.name ?? "—";
  const convs = conversations.filter((c) => c.title.toLowerCase().includes(q.toLowerCase()));

  return (
    <main className="main">
      <div className="topbar drag"><div className="topbar-title">Historique</div></div>
      <div className="page"><div className="page-inner">
        <div className="row" style={{ marginBottom: 16 }}>
          <div className="seg">
            <button className={tab === "conversations" ? "on" : ""} onClick={() => setTab("conversations")}>Conversations</button>
            <button className={tab === "runs" ? "on" : ""} onClick={() => setTab("runs")}>Exécutions des agents</button>
            <button className={tab === "audit" ? "on" : ""} onClick={() => setTab("audit")}>Journal d'audit</button>
          </div>
          <span className="spacer" />
          {tab === "conversations" && <input className="input" style={{ width: 260 }} placeholder="Rechercher…" value={q} onChange={(e) => setQ(e.target.value)} />}
        </div>

        {tab === "conversations" && (
          <table className="table">
            <thead><tr><th>Titre</th><th>Projet</th><th>Type</th><th>Dernière activité</th></tr></thead>
            <tbody>{convs.map((c) => (
              <tr key={c.id} style={{ cursor: "pointer" }} onClick={() => openConversation(c.id)}>
                <td><Icon name={c.kind === "mission" ? "rocket" : "chat"} size={13} /> {c.title}</td>
                <td>{pname(c.project_id)}</td><td>{c.kind === "mission" ? "Mission" : "Discussion"}</td><td>{time(c.updated_at)}</td>
              </tr>
            ))}</tbody>
          </table>
        )}

        {tab === "runs" && (
          <table className="table">
            <thead><tr><th>Agent</th><th>Rôle</th><th>Projet</th><th>Statut</th><th>Jetons (entrée/sortie)</th><th>Coût CLI</th><th>Début</th></tr></thead>
            <tbody>{runs.map((r) => (
              <tr key={r.id} style={{ cursor: "pointer" }} onClick={async () => setEvents({ run: r, list: await call("runs.events", { run_id: r.id }) })}>
                <td style={{ color: AGENTS[r.agent as AgentId]?.color, fontWeight: 600 }}>{AGENTS[r.agent as AgentId]?.name}</td>
                <td>{r.purpose}</td><td>{pname(r.project_id)}</td>
                <td><span className={`chip ${r.status === "completed" ? "ok" : r.status === "running" ? "warn" : "err"}`}>{r.status}</span></td>
                <td className="small">{r.usage?.input_tokens != null ? `${r.usage.input_tokens.toLocaleString("fr-FR")} / ${(r.usage.output_tokens ?? 0).toLocaleString("fr-FR")}` : "—"}</td>
                <td className="small">{r.usage?.cost_usd ? `${r.usage.cost_usd.toFixed(3)} $` : "—"}</td>
                <td className="small">{time(r.started_at)}</td>
              </tr>
            ))}</tbody>
          </table>
        )}

        {tab === "audit" && (
          <table className="table">
            <thead><tr><th>Date</th><th>Acteur</th><th>Action</th><th>Cible</th></tr></thead>
            <tbody>{audit.map((a) => (
              <tr key={a.id}><td className="small">{time(a.ts)}</td><td>{a.actor}</td><td><code>{a.action}</code></td><td className="small mono" style={{ overflowWrap: "anywhere" }}>{a.target}</td></tr>
            ))}</tbody>
          </table>
        )}

        {events && (
          <Modal title={`Exécution ${events.run.id}`} onClose={() => setEvents(null)}>
            <dl className="kv" style={{ marginBottom: 10 }}>
              <dt>Commande</dt><dd className="mono small">{(events.run.argv ?? []).join(" ")}</dd>
              <dt>Session</dt><dd className="mono small">{events.run.session_id ?? "—"}</dd>
              {events.run.error && <><dt>Erreur</dt><dd style={{ color: "var(--err)" }}>{events.run.error}</dd></>}
            </dl>
            <div className="console" style={{ maxHeight: "50vh" }}>
              {events.list.filter((e) => e.type !== "text_delta").map((e) => `${new Date(e.ts * 1000).toLocaleTimeString("fr-FR")}  ${e.type.padEnd(12)} ${summarize(e.data)}`).join("\n")}
            </div>
          </Modal>
        )}
      </div></div>
    </main>
  );
}

function summarize(d: any): string {
  const { type: _t, ...rest } = d ?? {};
  const s = JSON.stringify(rest);
  return s.length > 220 ? s.slice(0, 219) + "…" : s;
}
