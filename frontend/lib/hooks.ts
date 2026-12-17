import { useEffect, useRef, useState } from "react";

export function useDebouncedValue<T>(value: T, delayMs = 250): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}

/**
 * Synchronizes key-value state to the browser's URL search parameters
 * so views, filters, tabs, and models can be bookmarked and shared.
 * Uses window.history.replaceState to prevent jarring page flashes.
 * Supports optional debounceMs to prevent browser history rate-limiting on slider drags.
 *
 * clearOnUnmount: for a panel that comes and goes inside a page (a tab), so its keys do not
 * stay in the URL once another tab is open. The panel must keep its settings somewhere else
 * (the filter store) to get them back when it reopens. Only the page it mounted on is
 * touched: leaving for another page never strips that page's own keys.
 */
export function useUrlSync(
  params: Record<string, string | number | undefined | null>,
  debounceMs = 0,
  options: { clearOnUnmount?: boolean } = {}
) {
  const isFirstRun = useRef(true);
  const serialized = JSON.stringify(params);
  const keysRef = useRef<string[]>([]);
  keysRef.current = Object.keys(params);
  const clearOnUnmount = options.clearOnUnmount ?? false;

  useEffect(() => {
    if (!clearOnUnmount || typeof window === "undefined") return;
    const mountedOn = window.location.pathname;
    return () => {
      const url = new URL(window.location.href);
      if (url.pathname !== mountedOn) return;
      let changed = false;
      for (const key of keysRef.current) {
        if (url.searchParams.has(key)) {
          url.searchParams.delete(key);
          changed = true;
        }
      }
      if (changed) window.history.replaceState(null, "", url.toString());
    };
  }, [clearOnUnmount]);

  useEffect(() => {
    if (typeof window === "undefined") return;

    if (isFirstRun.current) {
      isFirstRun.current = false;
      return;
    }

    const applySync = () => {
      const currentUrl = new URL(window.location.href);
      let changed = false;

      Object.entries(params).forEach(([key, val]) => {
        const existing = currentUrl.searchParams.get(key);
        if (
          val === undefined ||
          val === null ||
          val === "" ||
          val === "All" ||
          val === "All Plans" ||
          val === "All Options" ||
          val === "All Categories" ||
          val === "All Sub-Categories" ||
          val === "All Fund Houses"
        ) {
          if (existing !== null) {
            currentUrl.searchParams.delete(key);
            changed = true;
          }
        } else {
          const valStr = String(val);
          if (existing !== valStr) {
            currentUrl.searchParams.set(key, valStr);
            changed = true;
          }
        }
      });

      if (changed) {
        window.history.replaceState(null, "", currentUrl.toString());
      }
    };

    if (debounceMs > 0) {
      const timer = setTimeout(applySync, debounceMs);
      return () => clearTimeout(timer);
    } else {
      applySync();
    }
  }, [serialized, debounceMs]);
}

