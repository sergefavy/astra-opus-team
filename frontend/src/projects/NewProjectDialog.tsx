import { useState } from "react";
import { call, pickDirectory } from "../lib/backend";
import { act, newConversation, refreshProjects, setState, useStore } from "../lib/store";
import type { Project } from "../lib/types";
import { Modal } from "../components/ui";

export function NewProjectDialog({ onClose }: { onClose: () => void }) {
  const settings = useStore((s) => s.settings);
  const [mode, setMode] = useState<"new" | "open">("new");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [parent, setParent] = useState<string>(settings["workspace.projects_dir"] ?? "");
  const [path, setPath] = useState("");
  const [initGit, setInitGit] = useState(false);
  const [testCommand, setTestCommand] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setBusy(true);
    const p = await act(async () => {
      let project: Project;
      if (mode === "new") {
        project = await call("projects.create", { name, parent_dir: parent, description });
      } else {
        project = await call("projects.open", { path, name: name || undefined, description, init_git: initGit });
      }
      if (testCommand.trim()) project = await call("projects.update", { project_id: project.id, changes: { test_command: testCommand.trim() } });
      return project;
    }, mode === "new" ? "Projet créé." : "Projet ouvert.");
    setBusy(false);
    if (!p) return;
    await refreshProjects();
    setState({ projectId: p.id });
    await newConversation(p.id);
    onClose();
  };

  const valid = mode === "new" ? name.trim() && parent.trim() : path.trim();

  return (
    <Modal title={mode === "new" ? "Nouveau projet" : "Ouvrir un dépôt existant"} onClose={onClose}
      actions={<>
        <button className="btn" onClick={onClose}>Annuler</button>
        <button className="btn primary" disabled={!valid || busy} onClick={submit}>{busy ? "…" : mode === "new" ? "Créer" : "Ouvrir"}</button>
      </>}>
      <p className="hint">Chaque projet est un espace indépendant avec son dépôt Git, sa mémoire et son fichier de contexte <code>ASTRA_OPUS.md</code>.</p>
      <div className="seg" style={{ margin: "6px 0 16px" }}>
        <button className={mode === "new" ? "on" : ""} onClick={() => setMode("new")}>Nouveau dépôt</button>
        <button className={mode === "open" ? "on" : ""} onClick={() => setMode("open")}>Dépôt existant</button>
      </div>
      {mode === "new" ? (
        <>
          <div className="field">
            <label>Nom du projet</label>
            <input className="input" autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="ex. Contrôleur STM32" />
          </div>
          <div className="field">
            <label>Dossier parent</label>
            <div className="row">
              <input className="input mono" value={parent} onChange={(e) => setParent(e.target.value)} />
              <button className="btn" onClick={async () => { const d = await pickDirectory("Dossier parent", parent); if (d) setParent(d); }}>Choisir…</button>
            </div>
          </div>
        </>
      ) : (
        <>
          <div className="field">
            <label>Dossier du dépôt</label>
            <div className="row">
              <input className="input mono" value={path} onChange={(e) => setPath(e.target.value)} placeholder="/chemin/vers/le/depot" />
              <button className="btn" onClick={async () => { const d = await pickDirectory("Dépôt Git existant"); if (d) setPath(d); }}>Choisir…</button>
            </div>
          </div>
          <div className="field">
            <label>Nom affiché (facultatif)</label>
            <input className="input" value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          <label className="check" style={{ marginBottom: 14 }}>
            <input type="checkbox" checked={initGit} onChange={(e) => setInitGit(e.target.checked)} />
            Initialiser Git si le dossier n'est pas encore un dépôt
          </label>
        </>
      )}
      <div className="field">
        <label>Description et objectifs</label>
        <textarea className="textarea" value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Ce que le projet doit accomplir. Les agents liront ce texte." />
      </div>
      <div className="field">
        <label>Commande de test (facultatif)</label>
        <input className="input mono" value={testCommand} onChange={(e) => setTestCommand(e.target.value)} placeholder="ex. npm test, pytest -q, make test" />
        <span className="hint">Exécutée par l'orchestrateur après chaque tâche de Claude et avant toute fusion. Claude sera aussi autorisé à la lancer.</span>
      </div>
    </Modal>
  );
}
