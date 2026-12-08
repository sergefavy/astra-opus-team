import { useEffect, useState } from "react";
import { call, copyText, isTauri, openChatGPT } from "../lib/backend";
import { toast } from "../lib/store";
import { modelLine } from "../lib/models";
import type { LiveRun, Message } from "../lib/types";
import { AGENTS, Avatar, Icon, List, Markdown, time } from "../components/ui";

export function MessageItem({ m }: { m: Message }) {
  if (m.role === "system" && m.kind === "quota") return <QuotaCard m={m} />;
  if (m.role === "system") {
    return (
      <div className="msg system">
        <div className={`sys-line ${m.kind}`}>
          {m.kind === "error" ? "⚠" : m.kind === "warning" ? "!" : "·"} <Markdown text={m.content} />
        </div>
      </div>
    );
  }
  const who = m.role === "user" ? "user" : m.agent!;
  const meta = m.role === "user" ? { name: "Vous", role: m.kind === "mission" ? "Mission confiée à l'équipe" : targetLabel(m.payload?.target, m.payload?.develop) } : { name: AGENTS[m.agent!].name, role: AGENTS[m.agent!].role };
  return (
    <div className={`msg ${m.role}`}>
      <Avatar who={who} />
      <div className="msg-body">
        <div className="msg-head">
          <span className="msg-name" style={m.agent ? { color: AGENTS[m.agent].color } : undefined}>{meta.name}</span>
          <span className="msg-role">{meta.role}</span>
          <span className="msg-time">{time(m.created_at)}</span>
        </div>
        <Body m={m} />
      </div>
    </div>
  );
}

/** Quota de l'abonnement épuisé : on continue dans ChatGPT (site officiel) avec le contexte copié. */
function QuotaCard({ m }: { m: Message }) {
  const [open, setOpen] = useState(false);
  const context: string = m.payload?.context ?? "";
  const copy = async () => {
    const ok = await copyText(context);
    toast(ok ? "Contexte copié : collez-le dans ChatGPT (⌘V)." : "Copie impossible : ouvrez « Voir le contexte » et copiez-le à la main.", ok ? "info" : "error");
    return ok;
  };
  const continueInChatGPT = async () => {
    try {
      if (isTauri()) {
        await copy(); // la copie d'abord : elle exige que la fenêtre d'Astra ait encore le focus
        await openChatGPT();
      } else {
        const opening = openChatGPT(); // window.open synchrone, sinon le navigateur bloque la fenêtre
        await copy();
        await opening;
      }
    } catch (e) {
      toast(`ChatGPT n'a pas pu s'ouvrir : ${e}`, "error");
    }
  };
  return (
    <div className="msg system">
      <div className="quota-card">
        <div className="quota-title">⏳ <Markdown text={m.content} /></div>
        <div className="row" style={{ justifyContent: "center", marginTop: 8 }}>
          <button className="btn primary sm" onClick={continueInChatGPT}>Continuer dans ChatGPT</button>
          <button className="btn sm" onClick={copy}>Copier le contexte</button>
          <button className="btn ghost sm" onClick={() => setOpen(!open)}>{open ? "Masquer" : "Voir le contexte"}</button>
        </div>
        {open && <pre className="quota-context">{context}</pre>}
        <div className="hint" style={{ marginTop: 6 }}>ChatGPT s'ouvre dans une fenêtre flottante avec votre propre connexion. ASTRA ne lit ni ne pilote cette fenêtre.</div>
      </div>
    </div>
  );
}

function targetLabel(t?: string, develop?: boolean) {
  if (t === "TEAM") return "→ toute l'équipe";
  if (t === "CLAUDE_CODE") return develop ? "→ Claude (mode développement)" : "→ Claude";
  return "→ GPT";
}

function Body({ m }: { m: Message }) {
  const p = m.payload;
  switch (m.kind) {
    case "plan":
      return (
        <Structured title="Plan d'architecture" flow="GPT → Orchestrateur">
          <Markdown text={p.summary} />
          <h4>Analyse</h4><Markdown text={p.analysis} />
          <h4>Architecture</h4><Markdown text={p.architecture} />
          <h4>Décisions</h4><List items={p.decisions} />
          {p.risks?.length > 0 && <><h4>Risques</h4><List items={p.risks} /></>}
          <h4>Tâches ({p.tasks.length})</h4>
          <ol style={{ margin: 0, paddingLeft: 18 }}>{p.tasks.map((t: any, i: number) => <li key={i}><b>{t.title}</b> <span className="muted">· {t.priority}</span></li>)}</ol>
        </Structured>
      );
    case "dev_request":
      return (
        <Structured title={`${p.type === "CORRECTION_REQUEST" ? "Demande de correction" : "Demande de développement"} · ${p.task_id}`} flow="GPT → Claude" json={p}>
          <Markdown text={p.objective} />
          {p.requirements?.length > 0 && <><h4>Exigences</h4><List items={p.requirements} /></>}
          <h4>Critères d'acceptation</h4><List items={p.acceptance_criteria} />
        </Structured>
      );
    case "dev_report": {
      const r = p.report, v = p.verification;
      return (
        <Structured title={`Rapport de développement · ${r.task_id}`} flow="Claude → GPT" status={r.status} json={p}>
          <Markdown text={r.report} />
          <div className="grid-2" style={{ marginTop: 10 }}>
            <div><h4>Fichiers (vérifiés par Git)</h4>
              <List items={[...(v?.git?.created ?? []).map((f: string) => `+ ${f}`), ...(v?.git?.modified ?? []).map((f: string) => `~ ${f}`), ...(v?.git?.deleted ?? []).map((f: string) => `− ${f}`)]} empty="Aucun changement" />
            </div>
            <div><h4>Tests déclarés par Claude</h4>
              <List items={[...r.tests_passed.map((t: string) => `✓ ${t}`), ...r.tests_failed.map((t: string) => `✗ ${t}`)]} empty="Aucun" />
            </div>
          </div>
          {v?.tests && <><h4>Tests exécutés par l'orchestrateur</h4>
            <div className="row"><span className={`chip ${v.tests.passed ? "ok" : "err"}`}>{v.tests.passed ? "Réussis" : `Échec (code ${v.tests.exit_code})`}</span><code>{v.tests.command}</code><span className="muted small">{v.tests.duration_s} s</span></div></>}
          {r.problems?.length > 0 && <><h4>Problèmes</h4><List items={r.problems} /></>}
          {r.design_issues?.length > 0 && <><h4>Problèmes de conception signalés à GPT</h4><List items={r.design_issues} /></>}
          {v?.checkpoint && <div className="muted small" style={{ marginTop: 8 }}>Checkpoint <code>{v.checkpoint.tag}</code></div>}
          <ModelTag p={p} />
        </Structured>
      );
    }
    case "review":
      return (
        <Structured title="Revue de GPT" flow="GPT → Orchestrateur" status={p.verdict} json={p}>
          <Markdown text={p.summary} />
          {p.issues?.length > 0 && <><h4>Points relevés</h4><List items={p.issues} /></>}
          {p.correction_tasks?.length > 0 && <><h4>Corrections demandées</h4><List items={p.correction_tasks.map((t: any) => t.title)} /></>}
        </Structured>
      );
    case "final_report":
      return (
        <Structured title="Rapport final" flow={`Claude · ${p.path ?? ""}`}>
          <Markdown text={m.content} />
        </Structured>
      );
    case "image":
      return <ImageMessage row={p} />;
    default:
      return (
        <>
          <Markdown text={m.content} />
          {p?.changes && (p.changes.created.length + p.changes.modified.length + p.changes.deleted.length > 0) && (
            <div className="muted small" style={{ marginTop: 6 }}>
              Fichiers modifiés : {[...p.changes.created, ...p.changes.modified, ...p.changes.deleted].join(", ")}
            </div>
          )}
          {p?.usage && <Usage u={p.usage} />}
          <ModelTag p={p} />
        </>
      );
  }
}

function ModelTag({ p }: { p: any }) {
  const line = modelLine(p);
  return line ? <div className="model-tag" style={{ marginTop: 4 }}>{line}</div> : null;
}

function Usage({ u }: { u: any }) {
  const parts = [];
  if (u.input_tokens) parts.push(`${u.input_tokens.toLocaleString("fr-FR")} jetons en entrée`);
  if (u.output_tokens) parts.push(`${u.output_tokens.toLocaleString("fr-FR")} en sortie`);
  if (u.cost_usd) parts.push(`≈ ${u.cost_usd.toFixed(3)} $ (estimation de la CLI)`);
  return parts.length ? <div className="muted small" style={{ marginTop: 4 }}>{parts.join(" · ")}</div> : null;
}

function Structured({ title, flow, status, json, children }: { title: string; flow: string; status?: string; json?: any; children: React.ReactNode }) {
  const [raw, setRaw] = useState(false);
  const tone = !status ? "" : ["COMPLETED", "APPROVED"].includes(status) ? "ok" : ["PARTIAL", "CHANGES_REQUESTED"].includes(status) ? "warn" : "err";
  return (
    <div className="structured">
      <div className="structured-head">
        {title}
        {status && <span className={`chip ${tone}`}>{status}</span>}
        <span className="spacer" />
        <span className="flow">{flow}</span>
        {json && <button className="btn ghost sm" onClick={() => setRaw(!raw)}>{raw ? "Vue" : "JSON"}</button>}
      </div>
      <div className="structured-body">{raw ? <pre className="mono" style={{ margin: 0, whiteSpace: "pre-wrap" }}>{JSON.stringify(json, null, 2)}</pre> : children}</div>
    </div>
  );
}

function ImageMessage({ row }: { row: any }) {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    call("images.read", { project_id: row.project_id, path: row.path }).then((r: any) => setSrc(`data:${r.mime};base64,${r.data}`)).catch(() => setSrc(null));
  }, [row.project_id, row.path]);
  return (
    <div>
      <div className="muted small" style={{ marginBottom: 6 }}>« {row.prompt} »</div>
      {src ? <img className="img-inline" src={src} alt={row.prompt} /> : <div className="muted small">Image : {row.path}</div>}
      <div className="muted small" style={{ marginTop: 4 }}>{row.path} · {row.model}{row.cost_usd != null ? ` · ≈ ${Number(row.cost_usd).toFixed(3)} $` : ""}</div>
    </div>
  );
}

export function LiveRunView({ run, onStop }: { run: LiveRun; onStop?: () => void }) {
  const meta = AGENTS[run.agent];
  const purpose: Record<string, string> = { plan: "conçoit l'architecture", develop: "développe", review: "examine le travail", report: "rédige le rapport", chat: "répond" };
  return (
    <div className="msg">
      <Avatar who={run.agent} />
      <div className="msg-body live">
        <div className="msg-head">
          <span className="msg-name" style={{ color: meta.color }}>{meta.name}</span>
          <span className="msg-role"><span className="dot ok pulse" /> {purpose[run.purpose] ?? "travaille"}…</span>
          <span className="spacer" />
          {onStop && <button className="btn sm" onClick={onStop}><Icon name="stop" size={12} /> Arrêter</button>}
        </div>
        {run.reasoning && <div className="reasoning">{run.reasoning.slice(-800)}</div>}
        {run.steps.length > 0 && (
          <div className="steps">
            {run.steps.slice(-8).map((s, i) => <Step key={i} s={s} />)}
          </div>
        )}
        {run.text ? <div className="cursor"><Markdown text={looksJson(run.text) ? "_Production de la réponse structurée…_" : run.text} /></div> : <div className="muted small cursor">En attente de la réponse</div>}
      </div>
    </div>
  );
}

function looksJson(t: string) {
  const s = t.trimStart();
  return s.startsWith("{") || s.startsWith("```json");
}

function Step({ s }: { s: any }) {
  if (s.type === "command") return <div className="step"><span className="step-kind">commande</span><span className="mono">{s.command}</span>{s.exit_code != null && <span className={s.exit_code === 0 ? "k-added" : "k-deleted"}>({s.exit_code})</span>}</div>;
  if (s.type === "file_change") return <div className="step"><span className="step-kind">fichier</span><span className="mono">{s.changes.map((c: any) => `${c.kind} ${c.path}`).join(", ")}</span></div>;
  if (s.type === "tool") return <div className="step"><span className="step-kind">{s.status === "error" ? "erreur" : "outil"}</span><span className="mono">{s.name} {s.summary}</span></div>;
  if (s.type === "warning") return <div className="step" style={{ color: "var(--warn)" }}><span className="step-kind">attention</span><span>{s.message}</span></div>;
  if (s.type === "error") return <div className="step" style={{ color: "var(--err)" }}><span className="step-kind">erreur</span><span>{s.message}</span></div>;
  return null;
}
