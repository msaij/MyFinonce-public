import { describe, expect, it } from "vitest";

import { formatDate, formatDateTimeIst, formatSignedPct, toneOf, toneOfShown } from "./format";

describe("toneOfShown", () => {
  it("colours a value by what is printed, so a rounded zero is never red or green", () => {
    expect(formatSignedPct(-0.004, 2)).toBe("0.00%");
    expect(toneOf(-0.004)).toBe("neg");
    expect(toneOfShown(-0.004)).toBe("neutral");
    expect(toneOfShown(0.004)).toBe("neutral");
    expect(toneOfShown(-0.006)).toBe("neg");
    expect(toneOfShown(0.006)).toBe("pos");
    expect(toneOfShown(0.04, 1)).toBe("neutral");
  });

  it("is neutral for a missing value", () => {
    expect(toneOfShown(null)).toBe("neutral");
    expect(toneOfShown(undefined)).toBe("neutral");
    expect(toneOfShown(Number.NaN)).toBe("neutral");
  });
});

describe("formatDate", () => {
  it("shows a date-only value as the calendar date it names, in any browser zone", () => {
    // Read as UTC midnight, then formatted in a zone west of UTC, this used to print 07 Nov.
    expect(formatDate("2026-11-08")).toBe("08 Nov 2026");
  });

  it("shows a timestamp as its date in IST", () => {
    // 20:00 UTC on the 8th is already 01:30 on the 9th in India.
    expect(formatDate("2026-11-08T20:00:00Z")).toBe("09 Nov 2026");
  });

  it("returns a dash for nothing or nonsense", () => {
    expect(formatDate(null)).toBe("-");
    expect(formatDate("not a date")).toBe("-");
  });
});

describe("formatDateTimeIst", () => {
  it("always renders IST and says so", () => {
    expect(formatDateTimeIst(Date.UTC(2026, 10, 8, 18, 7) / 1000)).toBe("08 Nov 2026, 23:37 IST");
    expect(formatDateTimeIst("2026-11-08T18:07:05Z", { seconds: true })).toBe("08 Nov 2026, 23:37:05 IST");
    expect(formatDateTimeIst(null)).toBe("-");
  });
});
