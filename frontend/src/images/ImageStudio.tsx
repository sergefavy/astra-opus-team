import { useEffect, useState } from "react";
import { call, pickDirectory, pickImages } from "../lib/backend";
import { act, setState, useStore } from "../lib/store";
import { Icon, Modal, time } from "../components/ui";

export function ImageStudio() {
  const projects = useStore((s) => s.projects);
  const projectId = useStore((s) => s.projectId);
  const image = useStore((s) => s.image);
  const conversationId = useStore((s) => s.conversationId);
  const conversation = useStore((s) => s.conversations.find((c) => c.id === s.conversationId));
  const [pid, setPid] = useState<string | null>(projectId ?? projects[0]?.id ?? null);
  const [prompt, setPrompt] = useState("");
  const [size, setSize] = useState("auto");
  const [quality, setQuality] = useState("auto");
  const [refs, setRefs] = useState<string[]>([]);
  const [history, setHistory] = useState<any[]>([]);
  const [thumbs, setThumbs] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<any>(null);

  const load = async () => {
    if (!pid) return;
    const list = await call<any[]>("images.history", { project_id: pid });
    setHistory(list);
    for (const row of list.slice(0, 40)) {
      if (thumbs[row.id]) continue;
      call("images.read", { project_id: pid, path: row.path })
        .then((r: any) => setThumbs((t) => ({ ...t, [row.id]: `data:${r.mime};base64,${r.data}` })))
        .catch(() => undefined);
    }
  };
  useEffect(() => { load(); }, [pid]);

  const generate = async () => {
    if (!pid || !prompt.trim()) return;
    setBusy(true);
    const params: any = { project_id: pid, prompt, size, quality, conversation_id: conversation?.project_id === pid ? conversationId : undefined };
    const row = await act(() => (refs.length ? call("images.edit", { ...params, images: refs }) : call("images.generate", params)), "Image enregistrée dans le projet.");
    setBusy(false);
    if (row) { setRefs([]); load(); }
  };

  const ready = image?.state === "ready";
  return (
    <main className="main">
      <div className="topbar drag"><div className="topbar-title">Studio d'images · {image?.provider === "api" ? "API GPT Image" : "Codex image_gen"}</div></div>
      <div className="page"><div className="page-inner">
        {!ready && (
          <div className="card" style={{ marginBottom: 16 }}>
            <div className="card-title">{image?.provider === "api" ? "GPT Image n'est pas configuré" : "Codex n'est pas connecté"}</div>
            <p className="hint">{image?.provider === "api"
              ? "Ajoutez une clé API OpenAI dans les paramètres, ou revenez au fournisseur Codex (abonnement ChatGPT)."
              : "Connectez Codex (compte ChatGPT) dans les paramètres. Les images passent alors par votre abonnement, sans clé d'API."}</p>
            <button className="btn primary sm" onClick={() => setState({ view: "settings" })}>Ouvrir les paramètres</button>
          </div>
        )}
        <div className="card">
          <div className="row" style={{ marginBottom: 10 }}>
            <select className="select" style={{ width: 240 }} value={pid ?? ""} onChange={(e) => setPid(e.target.value || null)}>
              <option value="">Choisir un projet…</option>
              {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
            <select className="select" style={{ width: 150 }} value={size} onChange={(e) => setSize(e.target.value)}>
              {["auto", "1024x1024", "1536x1024", "1024x1536"].map((s) => <option key={s}>{s}</option>)}
            </select>
            <select className="select" style={{ width: 130 }} value={quality} onChange={(e) => setQuality(e.target.value)}>
              {["auto", "low", "medium", "high"].map((s) => <option key={s}>{s}</option>)}
            </select>
            <span className="muted small">{image?.model}</span>
          </div>
          <textarea className="textarea" value={prompt} onChange={(e) => setPrompt(e.target.value)} placeholder="Décrivez l'image : logo, maquette d'écran, illustration, schéma…" />
          <div className="row" style={{ marginTop: 10 }}>
            <button className="btn sm" disabled={!pid} onClick={async () => {
              // Les références sont d'abord copiées dans le projet : seules les images du projet partent vers l'API.
              const picked = await pickImages();
              const imported: string[] = [];
              for (const source of picked) {
                const row = await act(() => call<any>("images.import", { project_id: pid, source }));
                if (row?.path) imported.push(row.path);
              }
              setRefs([...refs, ...imported]);
            }}><Icon name="image" size={13} /> Images de référence</button>
            {refs.map((r) => <span key={r} className="chip">{r.split(/[\\/]/).pop()} <button className="btn ghost sm" style={{ height: 16, padding: 0 }} onClick={() => setRefs(refs.filter((x) => x !== r))}>×</button></span>)}
            <span className="spacer" />
            <button className="btn primary" disabled={!ready || !pid || !prompt.trim() || busy} onClick={generate}>{busy ? "Génération…" : refs.length ? "Modifier" : "Générer"}</button>
          </div>
          {image?.provider !== "api" && <div className="hint" style={{ marginTop: 6 }}>Codex génère l'image avec votre abonnement ChatGPT (offres payantes ; l'offre gratuite n'a pas l'outil). Comptez une à deux minutes.</div>}
          <div className="hint" style={{ marginTop: 6 }}>Les images sont enregistrées dans <code>assets/images/</code> du projet et peuvent être citées dans les tâches de Claude.</div>
        </div>

        <h3 style={{ fontSize: 14, margin: "22px 0 10px" }}>Historique du projet</h3>
        {history.length === 0 && <div className="empty">Aucune image pour ce projet.</div>}
        <div className="gallery">
          {history.map((row) => (
            <div key={row.id} className="thumb" onClick={() => setPreview(row)}>
              {thumbs[row.id] ? <img src={thumbs[row.id]} alt={row.prompt} /> : <div style={{ aspectRatio: "1", background: "var(--bg-sunk)" }} />}
              <div className="cap" title={row.prompt}>{row.prompt}</div>
            </div>
          ))}
        </div>

        {preview && pid && (
          <Modal title="Image" onClose={() => setPreview(null)} actions={<>
            <button className="btn" onClick={() => { setRefs([projectPath(projects, pid) + "/" + preview.path]); setPrompt(""); setPreview(null); }}>Utiliser comme référence</button>
            <button className="btn" onClick={async () => { const d = await pickDirectory("Exporter vers"); if (d) act(() => call("images.export", { project_id: pid, path: preview.path, dest_dir: d }), "Image exportée."); }}>Exporter…</button>
            <button className="btn primary" onClick={() => setPreview(null)}>Fermer</button>
          </>}>
            {thumbs[preview.id] && <img src={thumbs[preview.id]} alt="" style={{ width: "100%", borderRadius: 10 }} />}
            <p className="small">{preview.prompt}</p>
            <dl className="kv">
              <dt>Fichier</dt><dd className="mono small">{preview.path}</dd>
              <dt>Modèle</dt><dd>{preview.model} · {preview.size} · {preview.quality}</dd>
              <dt>Jetons</dt><dd>{preview.usage?.input_tokens ?? "—"} / {preview.usage?.output_tokens ?? "—"}</dd>
              <dt>Coût estimé</dt><dd>{preview.cost_usd != null ? `${Number(preview.cost_usd).toFixed(4)} $` : "tarifs non renseignés"}</dd>
              <dt>Créée</dt><dd>{time(preview.created_at)}</dd>
            </dl>
          </Modal>
        )}
      </div></div>
    </main>
  );
}

function projectPath(projects: { id: string; path: string }[], id: string) {
  return projects.find((p) => p.id === id)?.path ?? "";
}
