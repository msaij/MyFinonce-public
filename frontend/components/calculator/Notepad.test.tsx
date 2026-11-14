import React from "react";
import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// vitest compiles JSX with the classic runtime, and the app's components (written for
// Next's automatic runtime) do not import React themselves.
(globalThis as { React?: typeof React }).React = React;

import { NOTE_STORE_KEY, parseNote } from "@/lib/notepad";
import { Notepad } from "./Notepad";

describe("Notepad", () => {
  let container: HTMLDivElement;
  let root: Root;

  const mount = async () => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => root.render(<Notepad />));
  };
  const unmount = () => {
    act(() => root.unmount());
    container.remove();
  };

  beforeEach(async () => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-11-14T10:00:00Z"));
    localStorage.clear();
    await mount();
  });
  afterEach(() => {
    unmount();
    vi.useRealTimers();
  });

  const box = () => container.querySelector('textarea[aria-label="Notes"]') as HTMLTextAreaElement;
  const button = (name: string) => [...container.querySelectorAll("button")].find((b) => b.textContent?.trim() === name) as HTMLButtonElement;
  const status = () => container.querySelector('[role="status"]')?.textContent;
  const stored = () => parseNote(localStorage.getItem(NOTE_STORE_KEY));

  /** Sets the box's text the way typing does, so React's onChange fires. */
  const type = (text: string, inputType = "insertText") => {
    const setValue = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
    act(() => {
      setValue.call(box(), text);
      box().dispatchEvent(new InputEvent("input", { bubbles: true, inputType }));
    });
  };
  /** Lets `ms` pass, running the autosave timer if it falls due. */
  const wait = (ms: number) => act(() => void vi.advanceTimersByTime(ms));
  const press = (k: string, mods: KeyboardEventInit = { ctrlKey: true }) => {
    let notPrevented = true;
    act(() => {
      notPrevented = box().dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true, ...mods }));
    });
    return notPrevented;
  };

  it("saves shortly after typing stops, and shows the note again on the next visit", async () => {
    type("buy 10 units");
    expect(status()).toBe("Saving...");
    expect(stored()).toBeNull();
    wait(600);
    expect(status()).toBe("Saved");
    expect(stored()?.text).toBe("buy 10 units");

    unmount();
    await mount();
    expect(box().value).toBe("buy 10 units");
    expect(status()).toBe("Saved");
    // The undo history came back with it.
    act(() => button("Undo").click());
    expect(box().value).toBe("");
  });

  it("saves at once when the card goes away inside the autosave delay", () => {
    type("last words");
    expect(stored()).toBeNull();
    unmount();
    expect(stored()?.text).toBe("last words");
    container = document.createElement("div");
    root = createRoot(container);
  });

  it("treats a burst of typing as one step and a pause as the start of the next", () => {
    type("a");
    wait(200);
    type("ab");
    wait(1500);
    type("ab c");
    expect(press("z")).toBe(false);
    expect(box().value).toBe("ab");
    press("z");
    expect(box().value).toBe("");
    expect(button("Undo").disabled).toBe(true);
    press("y");
    expect(box().value).toBe("ab");
    press("Z", { ctrlKey: true, shiftKey: true });
    expect(box().value).toBe("ab c");
    expect(button("Redo").disabled).toBe(true);
  });

  it("makes a paste its own step even right after typing", () => {
    type("total: ");
    wait(100);
    type("total: 1,250", "insertFromPaste");
    wait(100);
    type("total: 1,250 ok");
    act(() => button("Undo").click());
    expect(box().value).toBe("total: 1,250");
    act(() => button("Undo").click());
    expect(box().value).toBe("total: ");
  });

  it("Clear empties the note and Undo brings it back", () => {
    type("keep me");
    wait(1500);
    act(() => button("Clear").click());
    expect(box().value).toBe("");
    act(() => button("Undo").click());
    expect(box().value).toBe("keep me");
  });

  it("leaves other Ctrl keys and plain letters alone", () => {
    expect(press("c")).toBe(true);
    expect(press("z", {})).toBe(true);
  });

  it("picks up a note changed in another tab", () => {
    const other = JSON.stringify({ text: "from the other tab", undo: ["x"], redo: [] });
    act(() => {
      localStorage.setItem(NOTE_STORE_KEY, other);
      window.dispatchEvent(new StorageEvent("storage", { key: NOTE_STORE_KEY, newValue: other }));
    });
    expect(box().value).toBe("from the other tab");
    wait(600);
    expect(status()).toBe("Saved");
  });

  it("keeps working, and says so, when the browser refuses to store", () => {
    const refuse = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("QuotaExceededError");
    });
    type("still here");
    wait(600);
    expect(status()).toBe("Not saved");
    expect(box().value).toBe("still here");
    refuse.mockRestore();
  });
});
