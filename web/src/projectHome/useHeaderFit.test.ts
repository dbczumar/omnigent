import { describe, expect, it } from "vitest";
import { chooseHeaderFit } from "./useHeaderFit";

const team = { open: 300, folded: 60 };
const spend = { full: 180, short: 70 };

describe("chooseHeaderFit", () => {
  it("shows everything when it fits", () => {
    expect(chooseHeaderFit({ room: 480, team, spend })).toEqual({
      teamFolded: false,
      spendShort: false,
      crowded: false,
    });
  });

  it("folds the team before shortening spend", () => {
    expect(chooseHeaderFit({ room: 400, team, spend })).toEqual({
      teamFolded: true,
      spendShort: false,
      crowded: false,
    });
  });

  it("then shows only the spend total", () => {
    expect(chooseHeaderFit({ room: 200, team, spend })).toEqual({
      teamFolded: true,
      spendShort: true,
      crowded: false,
    });
  });

  it("lets the title give way only when even that doesn't fit", () => {
    expect(chooseHeaderFit({ room: 100, team, spend })).toEqual({
      teamFolded: true,
      spendShort: true,
      crowded: true,
    });
    const crowded = { teamFolded: true, spendShort: true, crowded: true };
    expect(chooseHeaderFit({ room: 131, team, spend }, crowded)).toEqual(crowded);
    expect(chooseHeaderFit({ room: 133, team, spend }, crowded).crowded).toBe(false);
    // The date and lead chips truncate first.
    expect(chooseHeaderFit({ room: 100, team, spend, give: 40 }).crowded).toBe(false);
  });

  it("folds only the parts the row shows", () => {
    expect(chooseHeaderFit({ room: 100, team: null, spend })).toEqual({
      teamFolded: false,
      spendShort: true,
      crowded: false,
    });
    expect(chooseHeaderFit({ room: 100, team, spend: null })).toEqual({
      teamFolded: true,
      spendShort: false,
      crowded: false,
    });
  });

  it("keeps the form showing within 2px, so rounding can't flip it", () => {
    const open = { teamFolded: false, spendShort: false, crowded: false };
    const folded = { teamFolded: true, spendShort: false, crowded: false };
    expect(chooseHeaderFit({ room: 479.5, team, spend }, open)).toEqual(open);
    expect(chooseHeaderFit({ room: 480.5, team, spend }, folded)).toEqual(folded);
    expect(chooseHeaderFit({ room: 482.5, team, spend }, folded)).toEqual(open);
  });
});
