import { useEffect, useState } from "react";
import { call, confirmAsk } from "../lib/backend";
import { act, refreshAgents, setState, useStore } from "../lib/store";
import type { AgentId, AgentQuota, AgentStatus } from "../lib/types";
import { AGENTS, AgentStateChip, Icon, time } from "../components/ui";

export function TeamPage() {
  const agents = useStore((s) => s.agents);
  const image = useStore((s) => s.image);
  const live = useStore((s) => s.live);
  const conversations = useStore((s) => s.conversations);
  const running = Object.values(live);

  return (
    <main className="main">
      <div className="topbar drag">
        <div className="topbar-title">Équipe d'agents</div>
        <span className="spacer" />
        <button className="btn sm no-drag" onClick={() => act(() => refreshAgents(true), "État des agents mis à jour.")}><Icon name="refresh" size={13} /> Vérifier</button>
      </div>
      <div className="page"><div className="page-inner">
        <p className="page-lead">Chaque agent garde son domaine. GPT réfléchit et conçoit, Claude développe et documente, GPT Image crée les visuels. L'orchestrateur coordonne et enregistre toute délégation.</p>
        <div className="grid-3">
          {(["GPT_CODEX", "CLAUDE_CODE"] as AgentId[]).map((a) => <AgentCard key={a} id={a} st={agents[a]} />)}
          <div className="card">
            <div className="card-title"><span className="avatar GPT_IMAGE" style={{ width: 26, height: 26 }}>I</span> GPT Image</div>
            <div className="muted small" style={{ marginBottom: 10 }}>Visual Designer · {image?.provider === "api" ? "API OpenAI Images (clé dédiée)" : "outil image_gen de Codex (abonnement)"}</div>
            <span className={`chip ${image?.state === "ready" ? "ok" : image?.state === "error" ? "err" : "warn"}`}>
              {image?.state === "ready" ? "Prêt" : image?.state === "error" ? "Erreur" : image?.provider === "api" ? "Non configuré" : "Codex non connecté"}
            </span>
            <dl className="kv" style={{ marginTop: 12 }}>
              <dt>Modèle</dt><dd>{image?.model ?? "—"}</dd>
              {image?.provider === "api" && <><dt>Disponibles</dt><dd>{image?.models?.join(", ") || "—"}</dd></>}
            </dl>
            {image?.detail && <div className="hint" style={{ marginTop: 8 }}>{image.detail}</div>}
            {image?.error && <div className="small" style={{ color: "var(--err)", marginTop: 8 }}>{image.error}</div>}
            <div className="row" style={{ marginTop: 12 }}><button className="btn sm" onClick={() => setState({ view: "settings" })}>Configurer</button></div>
          </div>
        </div>

        <div className="card" style={{ marginTop: 18 }}>
          <div className="card-title">Missions et processus en cours</div>
          {running.length === 0 && <div className="muted small">Aucun agent ne travaille en ce moment.</div>}
          <table className="table" style={{ display: running.length ? "table" : "none" }}>
            <thead><tr><th>Agent</th><th>Activité</th><th>Conversation</th><th>Depuis</th><th /></tr></thead>
            <tbody>
              {running.map((r) => (
                <tr key={r.run_id}>
                  <td style={{ color: AGENTS[r.agent].color, fontWeight: 600 }}>{AGENTS[r.agent].name}</td>
                  <td>{r.purpose}{r.task_id ? ` · ${r.task_id.split(":").pop()}` : ""}</td>
                  <td>{conversations.find((c) => c.id === r.conversation_id)?.title ?? "—"}</td>
                  <td>{time(r.started_at)}</td>
                  <td><button className="btn sm danger" onClick={() => act(() => call("runs.cancel", { run_id: r.run_id }))}>Arrêter</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <RecentRuns />
      </div></div>
    </main>
  );
}

function AgentCard({ id, st }: { id: AgentId; st?: AgentStatus }) {
  const meta = AGENTS[id];
  const output = useStore((s) => s.loginOutput[id]);
  const info = useStore((s) => s.info);
  const install = id === "GPT_CODEX" ? "npm install -g @openai/codex" : "Voir https://docs.claude.com/claude-code (installateur officiel)";
  return (
    <div className="card">
      <div className="card-title"><span className={`avatar ${id}`} style={{ width: 26, height: 26 }}>{meta.short}</span> {meta.name}</div>
      <div className="muted small" style={{ marginBottom: 10 }}>{info?.roles[id]?.title} · {st?.display_name ?? ""}</div>
      <AgentStateChip st={st} />
      <dl className="kv" style={{ marginTop: 12 }}>
        <dt>Version</dt><dd>{st?.version ?? "—"}</dd>
        <dt>Exécutable</dt><dd className="mono small">{st?.executable ?? "—"}</dd>
        <dt>Connexion</dt><dd>{st?.logged_in ? `${st.auth_method ?? ""}${st.auth_detail ? ` · ${st.auth_detail}` : ""}` : "—"}</dd>
        <dt>Modèle</dt><dd>{st?.model || "par défaut de la CLI"}{st?.effort ? ` · réflexion ${st.effort}` : ""}</dd>
        <dt>Droits</dt><dd>{id === "GPT_CODEX" ? "Lecture seule (bac à sable Codex)" : "Écriture dans le projet, commandes autorisées seulement"}</dd>
        <dt>Quota</dt><dd><QuotaLine q={st?.quota} /></dd>
        <dt>Processus</dt><dd>{st?.running?.length ? `${st.running.length} en cours` : "aucun"}</dd>
      </dl>
      {st?.missing_features?.length ? <div className="small" style={{ color: "var(--err)", marginTop: 8 }}>Options manquantes : {st.missing_features.join(", ")}. Mettez la CLI à jour.</div> : null}
      {st?.error && <div className="small" style={{ color: "var(--err)", marginTop: 8 }}>{st.error}</div>}
      {st?.state === "absent" && <div className="hint" style={{ marginTop: 8 }}>Installation : <code>{install}</code></div>}
      <div className="row wrap" style={{ marginTop: 12 }}>
        {st?.installed && !st.logged_in && <button className="btn sm primary" onClick={() => act(() => call("agents.login", { agent: id }), "Connexion officielle lancée : terminez-la dans votre navigateur.")}>Se connecter</button>}
        {st?.logged_in && <button className="btn sm" onClick={async () => (await confirmAsk(`Déconnecter ${meta.name} ? La CLI officielle sera déconnectée pour toutes vos applications.`)) && act(() => call("agents.logout", { agent: id })).then(() => refreshAgents(true))}>Se déconnecter</button>}
        <button className="btn sm" onClick={() => setState({ view: "settings" })}>Modèle…</button>
      </div>
      {output?.length ? <div className="console" style={{ marginTop: 10 }}>{output.join("\n")}</div> : null}
    </div>
  );
}


function RecentRuns() {
  const [runs, setRuns] = useState<any[]>([]);
  const live = useStore((s) => s.live);
  useEffect(() => { call("runs.list", { limit: 12 }).then(setRuns); }, [Object.keys(live).length]);
  return (
    <div className="card" style={{ marginTop: 12 }}>
      <div className="card-title">Dernières communications</div>
      {runs.length === 0 && <div className="muted small">Aucune exécution.</div>}
      {runs.length > 0 && (
        <table className="table">
          <thead><tr><th>Agent</th><th>Rôle</th><th>Statut</th><th>Jetons</th><th>Début</th></tr></thead>
          <tbody>{runs.map((r) => (
            <tr key={r.id}>
              <td style={{ color: AGENTS[r.agent as AgentId]?.color, fontWeight: 600 }}>{AGENTS[r.agent as AgentId]?.name}</td>
              <td>{r.purpose}</td>
              <td><span className={`chip ${r.status === "completed" ? "ok" : r.status === "running" ? "warn" : "err"}`}>{r.status}</span></td>
              <td className="small">{r.usage?.input_tokens ? `${r.usage.input_tokens} / ${r.usage.output_tokens}` : "—"}</td>
              <td className="small">{time(r.started_at)}</td>
            </tr>
          ))}</tbody>
        </table>
      )}
    </div>
  );
}

function QuotaLine({ q }: { q?: AgentQuota }) {
  if (!q) return <>—</>;
  const reset = q.resets_at ? resetLabel(q.resets_at) : null;
  const win = q.window_minutes ? (q.window_minutes >= 1440 ? `${Math.round(q.window_minutes / 1440)} j` : `${Math.round(q.window_minutes / 60)} h`) : null;
  if (q.reached) {
    return <span style={{ color: "var(--err)" }}>Épuisé{reset ? ` · réinitialisation ${reset}` : ""}</span>;
  }
  if (q.used_percent == null) return <span className="muted">aucun refus observé</span>;
  return <>{Math.round(q.used_percent)} % utilisé{win ? ` (fenêtre ${win})` : ""}{reset ? ` · réinitialisation ${reset}` : ""}{q.plan_type ? ` · offre ${q.plan_type}` : ""}</>;
}

function resetLabel(ts: number) {
  const d = new Date(ts * 1000);
  const hm = d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === new Date().toDateString()) return `aujourd'hui ${hm}`;
  return `${d.toLocaleDateString("fr-FR", { weekday: "short", day: "numeric", month: "short" })} ${hm}`;
}
