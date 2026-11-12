import { describe, expect, it } from "vitest";

import type { MarketDay } from "./api/marketCalendar";
import { closesWhat, dayLabel, daysUntil, holidayTooltip, inDays, istParts, marketState, nextClosure, upcomingDays } from "./marketCalendar";

function day(date: string, name: string, over: Partial<MarketDay> = {}): MarketDay {
  const wd = new Date(`${date}T00:00:00Z`).getUTCDay();
  return { date, name, trading_closed: true, settlement_closed: true, muhurat: false, weekend: wd === 0 || wd === 6, commodity: null, ...over };
}

// Trimmed from NSE's 2026 lists.
const DAYS: MarketDay[] = [
  day("2026-08-15", "Independence Day", { settlement_closed: false }),
  day("2026-08-26", "Id-E-Milad", { trading_closed: false }),
  day("2026-11-08", "Diwali Laxmi Pujan", { muhurat: true, settlement_closed: false }),
  day("2026-11-10", "Diwali-Balipratipada", { commodity: { morning: "closed", evening: "open" } }),
  day("2026-11-24", "Prakash Gurpurb Sri Guru Nanak Dev"),
  day("2026-12-25", "Christmas"),
];

/** An instant given as IST wall-clock time. */
const ist = (s: string) => Date.parse(`${s}+05:30`);

describe("istParts", () => {
  it("reads IST whatever the instant's UTC date", () => {
    // 20:00 UTC on the 11th is 01:30 on the 12th in India.
    expect(istParts(Date.parse("2026-11-11T20:00:00Z"))).toEqual({ date: "2026-11-12", weekday: 4, minutes: 90 });
  });
});

describe("marketState", () => {
  it("is open only between 9:15 am and 3:30 pm on an ordinary weekday", () => {
    expect(marketState(ist("2026-11-12T09:14:00"), DAYS).dot).toBe("closed");
    expect(marketState(ist("2026-11-12T09:15:00"), DAYS).dot).toBe("open");
    expect(marketState(ist("2026-11-12T15:29:00"), DAYS).dot).toBe("open");
    expect(marketState(ist("2026-11-12T15:30:00"), DAYS).dot).toBe("closed");
  });

  it("is a holiday all day on a weekday on the trading list", () => {
    const s = marketState(ist("2026-11-10T11:00:00"), DAYS);
    expect(s.dot).toBe("holiday");
    expect(s.today?.name).toBe("Diwali-Balipratipada");
  });

  it("is amber all day when the market trades but banks are closed", () => {
    expect(marketState(ist("2026-08-26T11:00:00"), DAYS).dot).toBe("banks_closed");
    expect(marketState(ist("2026-08-26T19:00:00"), DAYS).dot).toBe("banks_closed");
  });

  it("is plain closed at a weekend, holiday or not", () => {
    expect(marketState(ist("2026-08-15T11:00:00"), DAYS).dot).toBe("closed");
    expect(marketState(ist("2026-11-14T11:00:00"), DAYS).dot).toBe("closed");
  });
});

describe("upcoming days", () => {
  it("lists weekday closures and a weekend Muhurat session, never today or a plain weekend holiday", () => {
    expect(upcomingDays(ist("2026-08-10T10:00:00"), DAYS, 3).map((d) => d.date)).toEqual(["2026-08-26", "2026-11-08", "2026-11-10"]);
    expect(upcomingDays(ist("2026-11-10T10:00:00"), DAYS).map((d) => d.date)).toEqual(["2026-11-24", "2026-12-25"]);
  });

  it("skips the Muhurat Sunday as the next holiday", () => {
    expect(nextClosure(ist("2026-11-01T10:00:00"), DAYS)?.date).toBe("2026-11-10");
  });

  it("has no next closure once the year's list runs out", () => {
    expect(nextClosure(ist("2026-12-28T10:00:00"), DAYS)).toBeNull();
  });
});

describe("wording", () => {
  it("counts days in IST", () => {
    expect(daysUntil(ist("2026-11-12T23:59:00"), "2026-11-24")).toBe(12);
    expect(inDays(0)).toBe("today");
    expect(inDays(1)).toBe("tomorrow");
    expect(inDays(12)).toBe("in 12 days");
  });

  it("labels a date with its weekday", () => {
    expect(dayLabel("2026-11-24")).toBe("Tue 24 Nov");
  });

  it("says what each kind of day closes", () => {
    expect(closesWhat(DAYS[3])).toBe("market and banks closed; commodity evening session open");
    expect(closesWhat(DAYS[1])).toBe("banks closed, market open: not a mutual-fund business day");
    expect(closesWhat(DAYS[2])).toMatch(/Muhurat/);
  });

  it("explains the dot, then lists what is coming", () => {
    const text = holidayTooltip(ist("2026-11-10T11:00:00"), DAYS, false);
    expect(text.split("\n")[0]).toBe("Red: market holiday today. Diwali-Balipratipada: market and banks closed; commodity evening session open.");
    expect(text).toContain("Tue 24 Nov (in 14 days) · Prakash Gurpurb Sri Guru Nanak Dev — market and banks closed");
    expect(text).not.toContain("could not be reached");
    expect(holidayTooltip(ist("2026-12-28T10:00:00"), DAYS, true)).toMatch(/next year's list in December[\s\S]*could not be reached/);
  });
});
