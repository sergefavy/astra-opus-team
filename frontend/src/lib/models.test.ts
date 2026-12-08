import { describe, expect, it } from "vitest";
import { modelLine } from "./models";

describe("modelLine", () => {
  it("affiche le modèle et l'effort", () => {
    expect(modelLine({ model: "haiku", effort: "low" })).toBe("haiku · effort low");
  });
  it("signale le repli", () => {
    expect(modelLine({ model: "opus", effort: "high", fallback_from: "fable" })).toBe("opus · effort high (fable refusé par le compte, remplacé)");
  });
  it("rien sans modèle", () => {
    expect(modelLine({ effort: "low" })).toBeNull();
    expect(modelLine(null)).toBeNull();
  });
});
