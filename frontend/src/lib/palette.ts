import { isTauri } from "./backend";

/**
 * Fenêtre « palette » sans barre de titre :
 * - Échap ou ⌘W (Ctrl+W) la masquent, le raccourci global ⌃⌥A la rappelle ;
 * - on la déplace en la glissant par une zone `.drag` (barres du haut).
 */
export function setupPalette() {
  if (!isTauri()) return;
  document.documentElement.classList.add("palette");

  // Côté Rust : masque la fenêtre et rend le clavier à l'application d'avant.
  const hide = async () => {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("hide_main");
  };

  // Phase de capture : une boîte de dialogue ouverte garde Échap pour elle.
  window.addEventListener("keydown", (e) => {
    if (e.isComposing || e.defaultPrevented) return;
    const closeKey = (e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "w";
    if (closeKey || (e.key === "Escape" && !document.querySelector(".overlay"))) {
      e.preventDefault();
      hide().catch(() => undefined);
    }
  }, true);

  window.addEventListener("mousedown", async (e) => {
    if (e.button !== 0 || e.detail > 1) return;
    const target = e.target as HTMLElement | null;
    if (!target?.closest(".drag") || target.closest(".no-drag, button, a, input, textarea, select, [contenteditable]")) return;
    const { getCurrentWindow } = await import("@tauri-apps/api/window");
    getCurrentWindow().startDragging().catch(() => undefined);
  });
}
