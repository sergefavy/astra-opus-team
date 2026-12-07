import { describe, expect, it, vi } from "vitest";

// Le transport réel n'est pas nécessaire pour tester la réduction des événements.
vi.mock("./backend", () => ({ backend: { onEvent: () => undefined }, call: vi.fn(async () => []) }));

import { getState, handleEvent, setState } from "./store";
import { classifyLine } from "../git/DiffView";

describe("événements temps réel", () => {
  it("assemble le texte en streaming puis retire l'exécution terminée", () => {
    setState({ live: {}, messages: { c1: [] } });
    handleEvent("run.started", { run_id: "r1", agent: "CLAUDE_CODE", purpose: "chat", conversation_id: "c1" });
    handleEvent("run.event", { run_id: "r1", event: { type: "text_delta", text: "Bon" } });
    handleEvent("run.event", { run_id: "r1", event: { type: "text_delta", text: "jour" } });
    handleEvent("run.event", { run_id: "r1", event: { type: "text", text: "Bonjour" } });
    handleEvent("run.event", { run_id: "r1", event: { type: "command", command: "npm test", exit_code: 0 } });
    expect(getState().live.r1.text).toBe("Bonjour");
    expect(getState().live.r1.steps).toHaveLength(1);
    handleEvent("message.created", { id: "m1", conversation_id: "c1", role: "agent", agent: "CLAUDE_CODE", kind: "text", content: "Bonjour", created_at: 1 });
    handleEvent("message.created", { id: "m1", conversation_id: "c1", role: "agent", agent: "CLAUDE_CODE", kind: "text", content: "Bonjour", created_at: 1 });
    expect(getState().messages.c1).toHaveLength(1); // pas de doublon
    handleEvent("run.finished", { run_id: "r1", status: "completed" });
    expect(getState().live.r1).toBeUndefined();
  });

  it("met en file les demandes d'autorisation", () => {
    setState({ approvals: [] });
    handleEvent("approval.requested", { id: "a1", action: "git.push", label: "Publication", summary: "x" });
    expect(getState().approvals).toHaveLength(1);
    handleEvent("approval.decided", { id: "a1", approved: false });
    expect(getState().approvals).toHaveLength(0);
  });
});

describe("diff", () => {
  it("classe les lignes", () => {
    expect(classifyLine("+ajout")).toBe("add");
    expect(classifyLine("-retrait")).toBe("del");
    expect(classifyLine("+++ b/fichier")).toBe("");
    expect(classifyLine("@@ -1 +1 @@")).toBe("hunk");
  });
});
