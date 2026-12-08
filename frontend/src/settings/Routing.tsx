import { useEffect, useState } from "react";
import { call } from "../lib/backend";
import { act } from "../lib/store";
import type { ModelOption, RoutingInfo } from "../lib/types";

const TOKENS: ModelOption[] = [
  { id: "@light", label: "Le plus léger du compte", description: "Choisi dans le catalogue GPT de votre compte." },
  { id: "@strong", label: "Le plus fort du compte", description: "Choisi dans le catalogue GPT de votre compte." },
];

/** Choix automatique : chaque type d'appel a son modèle et son effort, modifiables ici. */
export function RoutingGroup({ gpt, claude }: { gpt: ModelOption[]; claude: ModelOption[] }) {
  const [info, setInfo] = useState<RoutingInfo | null>(null);
  const load = () => call<RoutingInfo>("routing.info").then(setInfo).catch(() => undefined);
  useEffect(() => { load(); }, []);
  if (!info) return null;

  const save = async (key: string, value: unknown) => {
    await act(() => call("settings.set", { key, value }));
    await load();
  };
  const setRoute = (route: string, patch: Partial<{ model: string; effort: string }>) => {
    const table = { ...info.table, [route]: { ...info.table[route], ...patch } };
    return save("routing.table", table);
  };

  return (
    <>
      <label className="check">
        <input type="checkbox" checked={info.auto} onChange={(e) => save("routing.auto", e.target.checked)} />
        Choisir le modèle selon la tâche (recommandé : les tâches faciles partent vers les modèles économes)
      </label>
      {!info.auto && <p className="hint">Désactivé : chaque appel utilise le modèle et l'effort fixés plus haut.</p>}
      {info.auto && (
        <table className="routing">
          <thead><tr><th>Appel</th><th>Modèle</th><th>Effort</th><th /></tr></thead>
          <tbody>
            {Object.keys(info.defaults).map((route) => {
              const isGpt = route.startsWith("gpt.");
              const options = isGpt ? [...TOKENS, ...gpt] : claude;
              const row = info.table[route];
              const changed = row.model !== info.defaults[route].model || row.effort !== info.defaults[route].effort;
              const known = options.some((o) => o.id === row.model);
              const model = options.find((o) => o.id === row.model);
              const efforts = model?.efforts?.length ? model.efforts : ["low", "medium", "high", "xhigh", "max"];
              return (
                <tr key={route}>
                  <td>{info.labels[route] ?? route}</td>
                  <td>
                    <select className="select" value={row.model} title={model?.description}
                            onChange={(e) => setRoute(route, { model: e.target.value })}>
                      {!known && <option value={row.model}>{row.model}</option>}
                      {options.map((o) => <option key={o.id} value={o.id}>{optionLabel(o)}</option>)}
                    </select>
                  </td>
                  <td>
                    <select className="select" value={row.effort} onChange={(e) => setRoute(route, { effort: e.target.value })}>
                      {!efforts.includes(row.effort) && <option value={row.effort}>{row.effort}</option>}
                      {efforts.map((x) => <option key={x} value={x}>{x}</option>)}
                    </select>
                  </td>
                  <td>{changed && <button className="btn ghost small" title="Revenir au réglage par défaut"
                                          onClick={() => setRoute(route, info.defaults[route])}>Défaut</button>}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      <p className="hint">
        GPT décide de la difficulté de chaque tâche dans son plan (facile, moyenne, difficile, critique).
        Un modèle refusé par votre compte est remplacé automatiquement par le modèle disponible juste en dessous,
        et le message l'indique. Fable n'est jamais choisi d'office : selon l'offre, il consomme des crédits payants.
      </p>
    </>
  );
}

export function optionLabel(o: ModelOption): string {
  const tags = [o.hidden && "masqué", o.unavailable && "refusé par le compte"].filter(Boolean);
  return `${o.label}${o.label !== o.id && !o.id.startsWith("@") ? ` (${o.id})` : ""}${tags.length ? ` — ${tags.join(", ")}` : ""}`;
}
