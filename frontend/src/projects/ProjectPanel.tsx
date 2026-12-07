import { useEffect, useMemo, useState } from "react";
import { call, revealPath } from "../lib/backend";
import { act, refreshProjects, useStore } from "../lib/store";
import type { Mission, Project } from "../lib/types";
import { Icon, Modal, time } from "../components/ui";
import { DiffView } from "../git/DiffView";

type Tab = "changes" | "files" | "tasks" | "git" | "tests" | "memory";

export function ProjectPanel() {
  const projectId = useStore((s) => s.projectId);
  const conversation = useStore((s) => s.conversations.find((c) => c.id === s.conversationId));
  const pid = conversation?.project_id ?? projectId;
  const [tab, setTab] = useState<Tab>("changes");
  const [project, setProject] = useState<Project | null>(null);
  const gitTick = useStore((s) => s.gitTick);

  useEffect(() => {
    if (!pid) return setProject(null);
    call<Project>("projects.get", { project_id: pid }).then(setProject).catch(() => setProject(null));
  }, [pid, gitTick]);

  if (!pid || !project) {
    return (
      <aside className="panel">
        <div className="panel-tabs drag" />
        <div className="panel-body"><div className="empty">Aucun projet sélectionné.<br />Choisissez un projet dans la barre latérale.</div></div>
      </aside>
    );
  }

  const tabs: [Tab, string][] = [["changes", "Modifications"], ["files", "Fichiers"], ["tasks", "Tâches"], ["git", "Git"], ["tests", "Tests"], ["memory", "Mémoire"]];
  return (
    <aside className="panel">
      <div className="panel-tabs drag">
        {tabs.map(([t, label]) => <button key={t} className={`panel-tab no-drag ${tab === t ? "active" : ""}`} onClick={() => setTab(t)}>{label}</button>)}
      </div>
      <div className="panel-body">
        <div className="row" style={{ marginBottom: 12 }}>
          <div className="grow">
            <div style={{ fontWeight: 600 }}>{project.name}</div>
            <div className="muted small row"><Icon name="git" size={13} /> {project.branch ?? "—"} {project.busy && <span className="chip warn">{project.busy}</span>}</div>
          </div>
          <button className="btn sm ghost" title="Afficher dans le Finder / l'Explorateur" onClick={() => revealPath(project.path)}><Icon name="folder" size={14} /></button>
        </div>
        {!project.exists && <div className="chip err">Dossier introuvable sur le disque</div>}
        {tab === "changes" && <Changes project={project} />}
        {tab === "files" && <Files project={project} />}
        {tab === "tasks" && <Tasks project={project} />}
        {tab === "git" && <GitTab project={project} />}
        {tab === "tests" && <Tests project={project} />}
        {tab === "memory" && <MemoryTab project={project} />}
      </div>
    </aside>
  );
}

function useGit(project: Project) {
  const gitTick = useStore((s) => s.gitTick);
  const [status, setStatus] = useState<any>(null);
  useEffect(() => {
    call("git.status", { project_id: project.id }).then(setStatus).catch(() => setStatus(null));
  }, [project.id, gitTick]);
  return status;
}

function Changes({ project }: { project: Project }) {
  const status = useGit(project);
  const [diff, setDiff] = useState<{ path: string; text: string } | null>(null);
  const [label, setLabel] = useState("");
  if (!status) return <div className="empty">Chargement…</div>;
  if (!status.is_repo) return <div className="empty">Ce dossier n'est pas un dépôt Git.</div>;
  const open = async (path: string) => setDiff({ path, text: await call("git.diff", { project_id: project.id, path }) });
  return (
    <>
      <div className="row" style={{ marginBottom: 10 }}>
        <input className="input" placeholder="Nom du checkpoint" value={label} onChange={(e) => setLabel(e.target.value)} />
        <button className="btn sm" onClick={async () => { const r = await act(() => call("git.checkpoint", { project_id: project.id, label: label || "checkpoint manuel" }), "Checkpoint créé."); if (r) setLabel(""); }}>
          <Icon name="flag" size={13} /> Checkpoint
        </button>
      </div>
      {status.changes.length === 0 && <div className="empty">Aucune modification non enregistrée.</div>}
      {status.changes.map((c: any) => (
        <div key={c.path} className="change" onClick={() => open(c.path)}>
          <span className={`badge-k k-${c.kind}`}>{({ added: "A", modified: "M", deleted: "D", untracked: "U", renamed: "R" } as any)[c.kind] ?? "M"}</span>
          <span className="mono grow" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{c.path}</span>
        </div>
      ))}
      {diff && <Modal title={diff.path} onClose={() => setDiff(null)}><DiffView text={diff.text || "(nouveau fichier non suivi : pas de diff)"} /></Modal>}
    </>
  );
}

function Files({ project }: { project: Project }) {
  const status = useGit(project);
  const [filter, setFilter] = useState("");
  const [file, setFile] = useState<any>(null);
  const files: string[] = useMemo(() => (status?.files ?? []).filter((f: string) => f.toLowerCase().includes(filter.toLowerCase())), [status, filter]);
  return (
    <>
      <input className="input" placeholder="Filtrer les fichiers…" value={filter} onChange={(e) => setFilter(e.target.value)} style={{ marginBottom: 8 }} />
      <div className="tree">
        {files.slice(0, 600).map((f) => {
          const depth = f.split("/").length - 1;
          return <div key={f} className="tree-row" style={{ paddingLeft: 6 + depth * 12 }} title={f}
            onClick={async () => setFile(await call("projects.read_file", { project_id: project.id, path: f }))}>
            {f.split("/").pop()} {depth > 0 && <span className="muted">· {f.split("/").slice(0, -1).join("/")}</span>}
          </div>;
        })}
        {files.length > 600 && <div className="muted small">… {files.length - 600} fichiers de plus</div>}
        {files.length === 0 && <div className="empty">Aucun fichier.</div>}
      </div>
      {file && (
        <Modal title={file.path} onClose={() => setFile(null)}>
          {file.binary ? <div className="muted">Fichier binaire ({file.size} octets).</div> : <pre className="diff">{file.content}{file.truncated ? "\n… (tronqué)" : ""}</pre>}
        </Modal>
      )}
    </>
  );
}

function Tasks({ project }: { project: Project }) {
  const gitTick = useStore((s) => s.gitTick);
  const [missions, setMissions] = useState<Mission[]>([]);
  useEffect(() => {
    call<Mission[]>("missions.list", { project_id: project.id }).then(async (list) => {
      setMissions(await Promise.all(list.slice(0, 5).map((m) => call<Mission>("missions.get", { mission_id: m.id }))));
    });
  }, [project.id, gitTick]);
  if (!missions.length) return <div className="empty">Aucune mission pour ce projet.</div>;
  return (
    <>
      {missions.map((m) => (
        <div key={m.id} className="card" style={{ padding: 12 }}>
          <div className="row"><b className="grow" style={{ fontSize: 13 }}>{m.objective.slice(0, 80)}</b><span className="chip">{m.state}</span></div>
          <div className="muted small">{time(m.created_at)} · cycle {m.cycle + 1}/{m.max_cycles + 1}</div>
          {m.tasks.map((t) => (
            <div key={t.id} className="small row" style={{ marginTop: 4 }}>
              <span>{t.status === "DONE" ? "✅" : t.status === "FAILED" ? "❌" : t.status === "IN_PROGRESS" ? "⏳" : "·"}</span>
              <code>{t.request.task_id}</code><span className="grow">{t.title}</span>
              {t.verification?.tests && <span className={`chip ${t.verification.tests.passed ? "ok" : "err"}`}>tests</span>}
            </div>
          ))}
        </div>
      ))}
    </>
  );
}

function GitTab({ project }: { project: Project }) {
  const gitTick = useStore((s) => s.gitTick);
  const [log, setLog] = useState<any[]>([]);
  const [checkpoints, setCheckpoints] = useState<any[]>([]);
  const [branches, setBranches] = useState<any[]>([]);
  const [diff, setDiff] = useState<{ title: string; text: string } | null>(null);
  const [newBranch, setNewBranch] = useState("");
  const load = () => {
    call("git.log", { project_id: project.id, limit: 40 }).then(setLog).catch(() => setLog([]));
    call("git.checkpoints", { project_id: project.id }).then(setCheckpoints).catch(() => setCheckpoints([]));
    call("git.branches", { project_id: project.id }).then(setBranches).catch(() => setBranches([]));
  };
  useEffect(load, [project.id, gitTick]);
  return (
    <>
      <h4 className="muted small" style={{ margin: "0 0 6px" }}>BRANCHES</h4>
      {branches.map((b) => (
        <div key={b.name} className="change">
          <Icon name="git" size={13} /><span className="mono grow">{b.name}</span>
          {b.current ? <span className="chip ok">active</span> : <button className="btn sm ghost" onClick={() => act(() => call("git.switch", { project_id: project.id, name: b.name }), `Branche ${b.name}`).then(load)}>Basculer</button>}
        </div>
      ))}
      <div className="row" style={{ margin: "8px 0 16px" }}>
        <input className="input mono" placeholder="nouvelle-branche" value={newBranch} onChange={(e) => setNewBranch(e.target.value)} />
        <button className="btn sm" disabled={!newBranch} onClick={() => act(() => call("git.create_branch", { project_id: project.id, name: newBranch }), "Branche créée.").then(() => { setNewBranch(""); load(); })}>Créer</button>
      </div>
      <h4 className="muted small" style={{ margin: "0 0 6px" }}>CHECKPOINTS</h4>
      {checkpoints.length === 0 && <div className="muted small">Aucun checkpoint.</div>}
      {checkpoints.map((c) => (
        <div key={c.tag} className="commit row">
          <div className="grow"><div>{c.label}</div><div className="muted small">{time(c.time)} · <code>{c.sha}</code></div></div>
          <button className="btn sm" title="Crée une nouvelle branche à ce checkpoint, après avoir sauvegardé l'état actuel. Rien n'est supprimé."
            onClick={() => act(() => call("git.restore", { project_id: project.id, tag: c.tag }), "Checkpoint restauré sur une nouvelle branche.").then(load)}>Restaurer</button>
        </div>
      ))}
      <h4 className="muted small" style={{ margin: "16px 0 6px" }}>COMMITS</h4>
      {log.map((c) => (
        <div key={c.sha} className="commit" style={{ cursor: "pointer" }}
          onClick={async () => setDiff({ title: c.subject, text: await call("git.diff", { project_id: project.id, base: `${c.sha}~1`, target: c.sha }).catch(() => "(premier commit)") })}>
          <div>{c.subject}</div>
          <div className="muted small"><code>{c.short}</code> · {c.author} · {time(c.time)}</div>
        </div>
      ))}
      {diff && <Modal title={diff.title} onClose={() => setDiff(null)}><DiffView text={diff.text} /></Modal>}
    </>
  );
}

function Tests({ project }: { project: Project }) {
  const [cmd, setCmd] = useState(project.test_command);
  const [allowed, setAllowed] = useState<string>("");
  const [result, setResult] = useState<any>(null);
  const [running, setRunning] = useState(false);
  useEffect(() => { call<string[]>("projects.allowed_commands", { project_id: project.id }).then((c) => setAllowed(c.join("\n"))); }, [project.id]);
  return (
    <>
      <div className="field">
        <label>Commande de test</label>
        <div className="row">
          <input className="input mono" value={cmd} onChange={(e) => setCmd(e.target.value)} placeholder="npm test" />
          <button className="btn sm" onClick={() => act(() => call("projects.update", { project_id: project.id, changes: { test_command: cmd } }), "Enregistré.").then(refreshProjects)}>OK</button>
        </div>
      </div>
      <button className="btn primary" disabled={!project.test_command || running} onClick={async () => { setRunning(true); setResult(await act(() => call("projects.run_tests", { project_id: project.id }))); setRunning(false); }}>
        {running ? "Exécution…" : "Lancer les tests"}
      </button>
      {result && (
        <div style={{ marginTop: 12 }}>
          <div className="row"><span className={`chip ${result.passed ? "ok" : "err"}`}>{result.passed ? "Réussis" : `Échec (code ${result.exit_code})`}</span><span className="muted small">{result.duration_s} s</span></div>
          <pre className="diff" style={{ marginTop: 8 }}>{result.output_tail}</pre>
        </div>
      )}
      <div className="divider" />
      <div className="field">
        <label>Commandes que Claude peut exécuter</label>
        <textarea className="textarea mono" value={allowed} onChange={(e) => setAllowed(e.target.value)} placeholder={"npm test\nnpm run build"} />
        <span className="hint">Une par ligne. Transmises à Claude Code via <code>--allowedTools Bash(commande:*)</code>. Toute autre commande qui demanderait une confirmation est refusée. Chaînage (<code>;&amp;|</code>) interdit.</span>
        <button className="btn sm" onClick={() => act(() => call("projects.set_allowed_commands", { project_id: project.id, commands: allowed.split("\n") }), "Permissions mises à jour.")}>Enregistrer</button>
      </div>
    </>
  );
}

function MemoryTab({ project }: { project: Project }) {
  const [entries, setEntries] = useState<any[]>([]);
  const [cat, setCat] = useState("decision");
  const [text, setText] = useState("");
  const load = () => call("memory.list", { scope: project.id }).then(setEntries);
  useEffect(() => { load(); }, [project.id]);
  const labels: Record<string, string> = { objective: "Objectif", architecture: "Architecture", decision: "Décision", task: "Tâche", agent_history: "Historique agent", important_file: "Fichier important", report: "Rapport", issue: "Problème connu", state: "État actuel", note: "Note" };
  return (
    <>
      <div className="hint" style={{ marginBottom: 10 }}>Mémoire propre à ce projet, injectée dans les consignes des agents. Le fichier <code>ASTRA_OPUS.md</code> du dépôt la complète.</div>
      <div className="row" style={{ marginBottom: 6 }}>
        <select className="select" value={cat} onChange={(e) => setCat(e.target.value)} style={{ width: 150 }}>
          {Object.entries(labels).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <input className="input" value={text} onChange={(e) => setText(e.target.value)} placeholder="Ajouter à la mémoire…" />
        <button className="btn sm" disabled={!text} onClick={() => act(() => call("memory.add", { scope: project.id, category: cat, content: text })).then(() => { setText(""); load(); })}>+</button>
      </div>
      {entries.map((e) => (
        <div key={e.id} className="commit row" style={{ alignItems: "flex-start" }}>
          <div className="grow"><span className="chip">{labels[e.category] ?? e.category}</span> <span className="small">{e.content.slice(0, 400)}</span></div>
          <button className="btn sm ghost" onClick={() => act(() => call("memory.remove", { entry_id: e.id })).then(load)}><Icon name="x" size={12} /></button>
        </div>
      ))}
      {entries.length === 0 && <div className="empty">Mémoire vide.</div>}
    </>
  );
}
