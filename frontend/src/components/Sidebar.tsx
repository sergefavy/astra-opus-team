import { useState } from "react";
import logo from "../assets/logo.png";
import { newConversation, openConversation, setState, useStore } from "../lib/store";
import type { View } from "../lib/types";
import { NewProjectDialog } from "../projects/NewProjectDialog";
import { Icon } from "./ui";

export function Sidebar() {
  const conversations = useStore((s) => s.conversations);
  const projects = useStore((s) => s.projects);
  const conversationId = useStore((s) => s.conversationId);
  const projectId = useStore((s) => s.projectId);
  const view = useStore((s) => s.view);
  const agents = useStore((s) => s.agents);
  const [newProject, setNewProject] = useState(false);

  const go = (v: View) => setState({ view: v });
  const filtered = projectId ? conversations.filter((c) => c.project_id === projectId) : conversations;
  const project = projects.find((p) => p.id === projectId);
  const readyCount = Object.values(agents).filter((a) => a.state === "ready").length;

  return (
    <aside className="sidebar">
      <div className="sidebar-top drag">
        <div className="brand">
          <img className="brand-logo" src={logo} alt="" />
          <div>
            <div className="brand-name">ASTRA-OPUS TEAM</div>
            <div className="brand-sub">Équipe d'agents IA</div>
          </div>
        </div>
        <div className="sidebar-actions no-drag">
          <button className="nav-item primary" onClick={() => newConversation(projectId)}>
            <Icon name="plus" /> <span className="label">Nouveau chat</span>
          </button>
          <button className="nav-item primary" onClick={() => setNewProject(true)}>
            <Icon name="folder" /> <span className="label">Nouveau projet</span>
          </button>
        </div>
      </div>

      <div className="sidebar-scroll">
        <div className="sidebar-section">
          <div className="sidebar-title">
            Projets récents
            {projectId && <button className="btn ghost sm" onClick={() => setState({ projectId: null })}>Tous</button>}
          </div>
          {projects.length === 0 && <div className="hint" style={{ padding: "0 8px" }}>Aucun projet. Créez-en un ou ouvrez un dépôt Git existant.</div>}
          {projects.slice(0, 8).map((p) => (
            <button key={p.id} className={`nav-item ${p.id === projectId ? "active" : ""}`} title={p.path}
              onClick={() => setState({ projectId: p.id === projectId ? null : p.id, view: "chat" })}>
              <Icon name="folder" size={15} /> <span className="label">{p.name}</span>
            </button>
          ))}
        </div>

        <div className="sidebar-section">
          <div className="sidebar-title">{project ? `Conversations · ${project.name}` : "Conversations"}</div>
          {filtered.length === 0 && <div className="hint" style={{ padding: "0 8px" }}>Aucune conversation.</div>}
          {filtered.map((c) => (
            <button key={c.id} className={`nav-item ${c.id === conversationId && view === "chat" ? "active" : ""}`} onClick={() => openConversation(c.id)}>
              <Icon name={c.kind === "mission" ? "rocket" : "chat"} size={15} />
              <span className="label">{c.title}</span>
            </button>
          ))}
        </div>
      </div>

      <div className="sidebar-bottom">
        <button className={`nav-item ${view === "team" ? "active" : ""}`} onClick={() => go("team")}>
          <Icon name="team" /> <span className="label">Équipe d'agents</span>
          <span className="meta">{readyCount}/2</span>
        </button>
        <button className={`nav-item ${view === "images" ? "active" : ""}`} onClick={() => go("images")}>
          <Icon name="image" /> <span className="label">Studio d'images</span>
        </button>
        <button className={`nav-item ${view === "history" ? "active" : ""}`} onClick={() => go("history")}>
          <Icon name="history" /> <span className="label">Historique</span>
        </button>
        <button className={`nav-item ${view === "settings" ? "active" : ""}`} onClick={() => go("settings")}>
          <Icon name="settings" /> <span className="label">Paramètres</span>
        </button>
      </div>
      {newProject && <NewProjectDialog onClose={() => setNewProject(false)} />}
    </aside>
  );
}
