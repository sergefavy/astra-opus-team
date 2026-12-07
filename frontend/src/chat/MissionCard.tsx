import { useState } from "react";
import { call, confirmAsk } from "../lib/backend";
import { act, loadMission } from "../lib/store";
import type { Mission } from "../lib/types";
import { Icon } from "../components/ui";

const STAGES = [
  ["PLANNING", "Analyse GPT"],
  ["DEVELOPING", "Développement"],
  ["REVIEWING", "Revue GPT"],
  ["REPORTING", "Rapport final"],
  ["COMPLETED", "Terminé"],
] as const;

const STATE_LABEL: Record<string, string> = {
  CREATED: "Préparation", PLANNING: "GPT analyse", DEVELOPING: "Claude développe", REVIEWING: "GPT examine",
  REPORTING: "Rapport final", COMPLETED: "Terminée", FAILED: "Arrêtée", ESCALATED: "Escalade : décision requise", CANCELLED: "Annulée",
};

export function MissionCard({ m }: { m: Mission }) {
  const idx = STAGES.findIndex(([s]) => s === m.state);
  const stopped = ["FAILED", "ESCALATED", "CANCELLED"].includes(m.state);
  const reached = (i: number) => {
    if (m.state === "COMPLETED") return "done";
    if (stopped) {
      // On colore jusqu'à l'étape atteinte d'après ce qui existe.
      const last = m.review ? 2 : m.tasks.length ? 1 : m.plan ? 1 : 0;
      return i < last ? "done" : i === last ? "stopped" : "";
    }
    return i < idx ? "done" : i === idx ? "current" : "";
  };
  const [merging, setMerging] = useState(false);
  const run = async (method: string, ok?: string) => {
    await act(() => call(method, { mission_id: m.id }), ok);
    loadMission(m.id);
  };
  const tone = m.state === "COMPLETED" ? "ok" : stopped ? (m.state === "CANCELLED" ? "" : "err") : "warn";

  return (
    <div className="mission">
      <div className="mission-head">
        <Icon name="rocket" />
        <div className="grow">
          <div style={{ fontWeight: 600, fontSize: 13.5 }}>Mission · cycle {m.cycle + 1}/{m.max_cycles + 1}</div>
          <div className="muted small">{m.branch ? <>Branche <code>{m.branch}</code> depuis <code>{m.base_branch}</code></> : "Préparation de la branche"}</div>
        </div>
        <span className={`chip ${tone}`}>{m.paused && !stopped ? "En pause" : STATE_LABEL[m.state] ?? m.state}</span>
        {!stopped && m.state !== "COMPLETED" && (m.paused
          ? <button className="btn sm" onClick={() => run("missions.resume")}><Icon name="play" size={12} /> Reprendre</button>
          : <button className="btn sm" onClick={() => run("missions.pause", "Pause demandée : l'étape en cours se termine.")}><Icon name="pause" size={12} /> Pause</button>)}
        {(stopped) && <button className="btn sm primary" onClick={() => run("missions.resume")}>{m.state === "ESCALATED" ? "Un cycle de plus" : "Reprendre"}</button>}
        {stopped && <button className="btn sm" onClick={() => run("missions.relaunch", "Mission relancée.")}>Relancer</button>}
        {!["COMPLETED", "CANCELLED"].includes(m.state) && <button className="btn sm danger" onClick={async () => (await confirmAsk("Annuler la mission ? Le travail déjà fait reste sur la branche.")) && run("missions.cancel")}>Annuler</button>}
        {m.state === "COMPLETED" && (m.merged_sha
          ? <span className="chip ok" title={m.merged_sha}>Fusionnée dans {m.base_branch} · {m.merged_sha.slice(0, 8)}</span>
          : <button className="btn sm primary" disabled={merging} onClick={async () => { setMerging(true); try { await run("missions.merge", "Branche fusionnée."); } finally { setMerging(false); } }}>
              {merging ? "Tests puis fusion…" : `Fusionner dans ${m.base_branch}`}
            </button>)}
      </div>
      <div className="pipeline">
        {STAGES.map(([s, label], i) => (
          <div key={s} className={`stage ${reached(i)}`}><div className="stage-bar" />{label}</div>
        ))}
      </div>
      {m.error && <div className="sys-line error" style={{ padding: "8px 14px", justifyContent: "flex-start" }}>⚠ {m.error}</div>}
      {m.tasks.length > 0 && (
        <div className="task-list">
          {m.tasks.map((t) => (
            <div className="task" key={t.id}>
              <span>{t.status === "DONE" ? "✅" : t.status === "FAILED" ? "❌" : t.status === "IN_PROGRESS" ? <span className="dot warn pulse" /> : <span className="dot off" />}</span>
              <span><code>{t.request.task_id}</code> {t.title}{t.cycle > 0 && <span className="muted small"> · correction cycle {t.cycle}</span>}</span>
              <span className="muted small">{t.assigned_to === "CLAUDE_CODE" ? "Claude" : t.assigned_to}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
