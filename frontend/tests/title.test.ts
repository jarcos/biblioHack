import { describe, expect, it } from "vitest";

import { printedTitle } from "../src/lib/title";

describe("printedTitle", () => {
  it.each([
    ["Memorias / Isaac Asimov ; [traducción, Teresa de León].", "Memorias"],
    ["Cosas transparentes [Texto impreso] / Vladimir Nabokov.", "Cosas transparentes"],
    ["Ubik.", "Ubik"],
    ["Relatos [2] / Varios", "Relatos [2]"],
    ["Ficciones y/o ensayos", "Ficciones y/o ensayos"],
    ["Continuará...", "Continuará..."],
  ])("%s → %s", (printed, alone) => {
    expect(printedTitle(printed)).toBe(alone);
  });

  it("keeps a title that is all in brackets", () => {
    expect(printedTitle("[Novelas chinas]")).toBe("[Novelas chinas]");
  });
});
