import { useEffect, useState } from "react";
import { call, pickDirectory } from "../lib/backend";
import { act, applyTheme, refreshAgents, refreshSettings, useStore } from "../lib/store";
import { Icon } from "../components/ui";
import type { ModelOption } from "../lib/types";
import { RoutingGroup, optionLabel } from "./Routing";

export function SettingsPage() {
  const s = useStore((st) => st.settings);
  const info = useStore((st) => st.info);
  const agents = useStore((st) => st.agents);
  const image = useStore((st) => st.image);
  const [codexModels, setCodexModels] = useState<ModelOption[]>([]);
  const [claudeModels, setClaudeModels] = useState<ModelOption[]>([]);
  const [apiKey, setApiKey] = useState("");
  const [spend, setSpend] = useState<any>(null);

  useEffect(() => {
    call<ModelOption[]>("agents.models", { agent: "GPT_CODEX" }).then(setCodexModels).catch(() => undefined);
    call<ModelOption[]>("agents.models", { agent: "CLAUDE_CODE" }).then(setClaudeModels).catch(() => undefined);
    call("images.spend").then(setSpend).catch(() => undefined);
  }, []);

  const set = async (key: string, value: any) => {
    await act(() => call("settings.set", { key, value }));
    await refreshSettings();
    if (key.startsWith("codex.") || key.startsWith("claude.")) refreshAgents(false);
    if (key === "ui.theme") applyTheme(value);
  };
  const efforts = info?.efforts ?? {};
  const prices = s["image.prices"] ?? {};
  const imgModel = s["image.model"] ?? image?.model ?? "gpt-image-2";

  return (
    <main className="main">
      <div className="topbar drag"><div className="topbar-title">Paramètres</div></div>
      <div className="page"><div className="page-inner">

        <Group title="Connexion Codex (GPT)">
          <p className="hint">La connexion passe par le mécanisme officiel de Codex (compte ChatGPT). L'application ne lit ni ne stocke jamais vos identifiants. État : <b>{agents.GPT_CODEX?.state ?? "…"}</b>.</p>
          <div className="grid-2">
            <Field label="Modèle fixe" hint={fixedHint(s, "Catalogue lu sur votre compte. « Autre… » pour un modèle qui n'y figure pas (ex. gpt-6-astra sur une offre qui le propose).")}>
              <ModelSelect value={s["codex.model"]} options={codexModels} onChange={(v) => set("codex.model", v)} free />
            </Field>
            <Field label="Niveau de réflexion fixe" hint={s["routing.auto"] === false ? undefined : "Ignoré tant que le choix automatique est activé."}>
              <EffortSelect value={s["codex.effort"]} efforts={effortsOf(codexModels, s["codex.model"], efforts.GPT_CODEX)} onChange={(v) => set("codex.effort", v)} />
            </Field>
          </div>
          <Field label="Exécutable (facultatif)" hint="Laissez vide pour la détection automatique dans le PATH.">
            <PathInput value={s["codex.executable"]} onSave={(v) => set("codex.executable", v)} />
          </Field>
          <label className="check">
            <input type="checkbox" checked={!!s["codex.allow_write"]} onChange={(e) => act(() => call("agents.set_codex_write", { enabled: e.target.checked })).then(refreshSettings)} />
            Autoriser GPT à modifier des fichiers (bac à sable <code>workspace-write</code>, autorisation explicite demandée)
          </label>
        </Group>

        <Group title="Connexion Claude Code (Claude)">
          <p className="hint">Session officielle de Claude Code. Les permissions restent celles de Claude Code : jamais de contournement. État : <b>{agents.CLAUDE_CODE?.state ?? "…"}</b>.</p>
          <div className="grid-2">
            <Field label="Modèle fixe" hint={fixedHint(s, "Alias officiels de Claude Code, ou « Autre… » pour un nom complet.")}>
              <ModelSelect value={s["claude.model"]} options={claudeModels} onChange={(v) => set("claude.model", v)} free />
            </Field>
            <Field label="Niveau de réflexion fixe" hint={s["routing.auto"] === false ? undefined : "Ignoré tant que le choix automatique est activé."}>
              <EffortSelect value={s["claude.effort"]} efforts={effortsOf(claudeModels, s["claude.model"], efforts.CLAUDE_CODE)} onChange={(v) => set("claude.effort", v)} />
            </Field>
          </div>
          <Field label="Exécutable (facultatif)">
            <PathInput value={s["claude.executable"]} onSave={(v) => set("claude.executable", v)} />
          </Field>
        </Group>

        <Group title="Choix automatique des modèles">
          <RoutingGroup gpt={codexModels} claude={claudeModels} />
        </Group>

        <Group title="GPT Image">
          <div className="seg" style={{ marginBottom: 8 }}>
            {[["codex", "Codex (abonnement ChatGPT)"], ["api", "Clé d'API OpenAI"]].map(([v, l]) => (
              <button key={v} className={(s["image.provider"] ?? "codex") === v ? "on" : ""} onClick={() => set("image.provider", v).then(() => refreshAgents(false))}>{l}</button>
            ))}
          </div>
          {(s["image.provider"] ?? "codex") === "codex" ? (
            <p className="hint">Les images passent par l'outil intégré de Codex (image_gen), avec votre connexion ChatGPT : pas de clé, pas de coût en plus de l'abonnement. Le modèle suit la ligne « GPT — génération d'image » du choix automatique. L'offre gratuite de ChatGPT ne propose pas cet outil : l'application le signale.</p>
          ) : (
          <>
          <p className="hint">Connecteur séparé de Codex : il utilise une clé API OpenAI dédiée, rangée dans le trousseau du système (jamais dans la base de données).</p>
          <Field label={`Clé API ${s["image.configured"] ? "(configurée)" : "(non configurée)"}`}>
            <div className="row">
              <input className="input mono" type="password" autoComplete="off" value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder={s["image.configured"] ? "••••••••  (saisir pour remplacer)" : "sk-…"} />
              <button className="btn" disabled={!apiKey} onClick={() => act(() => call("images.set_key", { key: apiKey }), "Clé enregistrée dans le trousseau.").then(() => { setApiKey(""); refreshSettings(); refreshAgents(false); })}>Enregistrer</button>
              {s["image.configured"] && <button className="btn danger" onClick={() => act(() => call("images.set_key", { key: "" }), "Clé supprimée.").then(() => { refreshSettings(); refreshAgents(false); })}>Supprimer</button>}
            </div>
          </Field>
          <div className="grid-2">
            <Field label="Modèle d'image" hint="Liste lue sur votre compte OpenAI.">
              <ModelSelect value={s["image.model"]} options={image?.models ?? []} onChange={(v) => set("image.model", v)} free />
            </Field>
            <Field label="Budget mensuel (USD)" hint={spend ? `Dépense estimée ce mois : ${Number(spend.month_usd).toFixed(2)} $` : ""}>
              <NumberInput value={s["image.monthly_budget_usd"]} onSave={(v) => set("image.monthly_budget_usd", v)} />
            </Field>
          </div>
          <Field label={`Tarifs pour ${imgModel} (USD par million de jetons)`} hint="Saisissez les tarifs publiés par OpenAI pour estimer les coûts. Sans tarif, seuls les jetons sont comptés.">
            <div className="row">
              <NumberInput placeholder="entrée" value={prices[imgModel]?.input_per_mtok} onSave={(v) => set("image.prices", { ...prices, [imgModel]: { ...prices[imgModel], input_per_mtok: v } })} />
              <NumberInput placeholder="sortie" value={prices[imgModel]?.output_per_mtok} onSave={(v) => set("image.prices", { ...prices, [imgModel]: { ...prices[imgModel], output_per_mtok: v } })} />
            </div>
          </Field>
          </>
          )}
        </Group>

        <Group title="Workflow et Git">
          <div className="grid-2">
            <Field label="Cycles de correction avant escalade">
              <input className="input" type="number" min={0} max={10} value={s["workflow.max_cycles"] ?? 3} onChange={(e) => set("workflow.max_cycles", Number(e.target.value))} />
            </Field>
            <Field label="Branche par défaut des nouveaux dépôts">
              <PathInput value={s["git.default_branch"]} onSave={(v) => set("git.default_branch", v || "main")} />
            </Field>
          </div>
          <Field label="Branches protégées" hint="Une fusion vers ces branches exige votre autorisation explicite.">
            <PathInput value={(s["git.protected_branches"] ?? []).join(", ")} onSave={(v) => set("git.protected_branches", v.split(",").map((x: string) => x.trim()).filter(Boolean))} />
          </Field>
          <label className="check">
            <input type="checkbox" checked={!!s["git.allow_push"]} onChange={(e) => set("git.allow_push", e.target.checked)} />
            Autoriser la publication vers un dépôt distant (chaque push reste soumis à autorisation)
          </label>
        </Group>

        <Group title="Répertoires de travail et sécurité">
          <Field label="Dossier des nouveaux projets">
            <div className="row">
              <PathInput value={s["workspace.projects_dir"]} onSave={(v) => set("workspace.projects_dir", v)} />
              <button className="btn" onClick={async () => { const d = await pickDirectory("Dossier des projets", s["workspace.projects_dir"]); if (d) set("workspace.projects_dir", d); }}>Choisir…</button>
            </div>
          </Field>
          <Field label="Racines autorisées (une par ligne)" hint="Si renseigné, aucun projet ne peut être créé ou ouvert en dehors de ces dossiers. Les dossiers système sont toujours refusés.">
            <TextAreaSave value={(s["security.allowed_roots"] ?? []).join("\n")} onSave={(v) => set("security.allowed_roots", v.split("\n").map((x) => x.trim()).filter(Boolean))} />
          </Field>
          <div className="row">
            <button className="btn" onClick={() => act(() => call("app.backup"), "Sauvegarde créée.")}><Icon name="check" size={13} /> Sauvegarder la base maintenant</button>
          </div>
        </Group>

        <Group title="Apparence">
          <div className="seg">
            {[["system", "Système"], ["light", "Clair"], ["dark", "Sombre"]].map(([v, l]) => (
              <button key={v} className={(s["ui.theme"] ?? "system") === v ? "on" : ""} onClick={() => set("ui.theme", v)}>{l}</button>
            ))}
          </div>
        </Group>

        <Group title="À propos">
          <dl className="kv">
            <dt>Version</dt><dd>{info?.version}</dd>
            <dt>Plateforme</dt><dd>{info?.platform}</dd>
            <dt>Données locales</dt><dd className="mono small">{info?.data_dir}</dd>
          </dl>
        </Group>
      </div></div>
    </main>
  );
}

function Group({ title, children }: { title: string; children: React.ReactNode }) {
  return <section className="settings-group card"><h3>{title}</h3>{children}</section>;
}

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return <div className="field"><label>{label}</label>{children}{hint && <span className="hint">{hint}</span>}</div>;
}

function ModelSelect({ value, options, onChange, free }: { value?: string; options: (string | ModelOption)[]; onChange: (v: string | null) => void; free?: boolean }) {
  const [custom, setCustom] = useState(false);
  const opts: ModelOption[] = options.map((o) => (typeof o === "string" ? { id: o, label: o } : o));
  const list = value && !opts.some((o) => o.id === value) ? [{ id: value, label: value }, ...opts] : opts;
  const current = list.find((o) => o.id === value);
  if (custom) return <PathInput value={value} onSave={(v) => { onChange(v || null); setCustom(false); }} />;
  return (
    <select className="select" value={value ?? ""} title={current?.description} onChange={(e) => (e.target.value === "__custom" ? setCustom(true) : onChange(e.target.value || null))}>
      <option value="">Par défaut de la CLI</option>
      {list.map((m) => <option key={m.id} value={m.id} title={m.description}>{optionLabel(m)}</option>)}
      {free && <option value="__custom">Autre…</option>}
    </select>
  );
}

function EffortSelect({ value, efforts, onChange }: { value?: string; efforts: string[]; onChange: (v: string | null) => void }) {
  return (
    <select className="select" value={value ?? ""} onChange={(e) => onChange(e.target.value || null)}>
      <option value="">Par défaut de la CLI</option>
      {value && !efforts.includes(value) && <option value={value}>{value}</option>}
      {efforts.map((e) => <option key={e} value={e}>{e}</option>)}
    </select>
  );
}

/** Efforts acceptés par le modèle choisi (catalogue Codex), sinon la liste générale. */
function effortsOf(models: ModelOption[], model: string | undefined, fallback: string[] = []): string[] {
  const m = models.find((x) => x.id === model);
  return m?.efforts?.length ? m.efforts : fallback;
}

function fixedHint(s: Record<string, any>, base: string): string {
  return s["routing.auto"] === false ? base : `${base} Ignoré tant que le choix automatique est activé.`;
}

function PathInput({ value, onSave }: { value?: string; onSave: (v: string) => void }) {
  const [v, setV] = useState(value ?? "");
  useEffect(() => setV(value ?? ""), [value]);
  return <input className="input mono" value={v} onChange={(e) => setV(e.target.value)} onBlur={() => v !== (value ?? "") && onSave(v.trim())} onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()} />;
}

function NumberInput({ value, onSave, placeholder }: { value?: number; onSave: (v: number | null) => void; placeholder?: string }) {
  const [v, setV] = useState(value?.toString() ?? "");
  useEffect(() => setV(value?.toString() ?? ""), [value]);
  return <input className="input" inputMode="decimal" placeholder={placeholder} value={v} onChange={(e) => setV(e.target.value)} onBlur={() => onSave(v === "" ? null : Number(v.replace(",", ".")))} />;
}

function TextAreaSave({ value, onSave }: { value: string; onSave: (v: string) => void }) {
  const [v, setV] = useState(value);
  useEffect(() => setV(value), [value]);
  return <textarea className="textarea mono" value={v} onChange={(e) => setV(e.target.value)} onBlur={() => v !== value && onSave(v)} />;
}
