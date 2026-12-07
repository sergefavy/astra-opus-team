import { useEffect } from "react";
import logo from "./assets/logo.png";
import { call } from "./lib/backend";
import { act, boot, useStore } from "./lib/store";
import { Sidebar } from "./components/Sidebar";
import { Modal } from "./components/ui";
import { ChatView } from "./chat/ChatView";
import { ProjectPanel } from "./projects/ProjectPanel";
import { TeamPage } from "./agents/TeamPage";
import { SettingsPage } from "./settings/SettingsPage";
import { HistoryPage } from "./projects/HistoryPage";
import { ImageStudio } from "./images/ImageStudio";

export function App() {
  const bootState = useStore((s) => s.boot);
  const bootError = useStore((s) => s.bootError);
  const view = useStore((s) => s.view);
  const panelOpen = useStore((s) => s.panelOpen);

  useEffect(() => { boot(); }, []);

  if (bootState !== "ready") {
    return (
      <div className="boot drag">
        <div>
          <img src={logo} alt="" />
          <h2 style={{ margin: "14px 0 6px" }}>ASTRA-OPUS TEAM</h2>
          {bootState === "connecting" ? <div className="muted"><span className="dot ok pulse" /> Démarrage de l'orchestrateur…</div>
            : <div className="no-drag"><div style={{ color: "var(--err)", maxWidth: 520 }}>{bootError}</div>
                <button className="btn" style={{ marginTop: 14 }} onClick={() => window.location.reload()}>Réessayer</button></div>}
        </div>
      </div>
    );
  }

  const withPanel = view === "chat" && panelOpen;
  return (
    <div className={`app ${withPanel ? "with-panel" : ""}`}>
      <Sidebar />
      {view === "chat" && <ChatView />}
      {view === "team" && <TeamPage />}
      {view === "settings" && <SettingsPage />}
      {view === "history" && <HistoryPage />}
      {view === "images" && <ImageStudio />}
      {withPanel && <ProjectPanel />}
      <Approvals />
      <Toasts />
    </div>
  );
}

/** Autorisations explicites demandées par l'orchestrateur (fusion protégée, push, budget…). */
function Approvals() {
  const approvals = useStore((s) => s.approvals);
  const a = approvals[0];
  if (!a) return null;
  const decide = (approved: boolean) => act(() => call("approvals.decide", { approval_id: a.id, approved }));
  return (
    <Modal title={`Autorisation requise · ${a.label}`} onClose={() => decide(false)}
      actions={<><button className="btn" onClick={() => decide(false)}>Refuser</button><button className="btn primary" onClick={() => decide(true)}>Autoriser</button></>}>
      <p>{a.summary}</p>
      {a.details && Object.keys(a.details).length > 0 && <pre className="diff" style={{ whiteSpace: "pre-wrap" }}>{JSON.stringify(a.details, null, 2)}</pre>}
      <p className="hint">Cette décision est enregistrée dans le journal d'audit.</p>
    </Modal>
  );
}

function Toasts() {
  const toasts = useStore((s) => s.toasts);
  return <div className="toasts">{toasts.map((t) => <div key={t.id} className={`toast ${t.tone}`}>{t.text}</div>)}</div>;
}
