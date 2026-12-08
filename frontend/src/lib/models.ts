/** Ligne « modèle · effort » affichée sous une réponse, avec le repli éventuel. */
export function modelLine(p: { model?: string; effort?: string; fallback_from?: string } | null | undefined): string | null {
  if (!p?.model) return null;
  const parts = [p.model];
  if (p.effort) parts.push(`effort ${p.effort}`);
  let line = parts.join(" · ");
  if (p.fallback_from) line += ` (${p.fallback_from} refusé par le compte, remplacé)`;
  return line;
}
