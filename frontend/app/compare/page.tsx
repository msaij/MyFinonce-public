import { redirect } from "next/navigation";

/** Compare & Simulate is a tab of the Overview now (Nov 2026). Old links and bookmarks land
 *  there with their funds and Backtest settings; this page's own `tab=backtest` is the
 *  Overview tab's `subTab=backtest`. */
export default function ComparePage({ searchParams }: { searchParams: Record<string, string | string[] | undefined> }) {
  const next = new URLSearchParams({ tab: "compare" });
  if (searchParams.tab === "backtest") next.set("subTab", "backtest");
  for (const [key, value] of Object.entries(searchParams)) {
    if (key === "tab" || key === "subTab" || value === undefined) continue;
    for (const v of Array.isArray(value) ? value : [value]) next.append(key, v);
  }
  redirect(`/?${next.toString()}`);
}
