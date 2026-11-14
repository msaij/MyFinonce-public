"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { EMPTY_NOTE, NOTE_STORE_KEY, type NoteState, STEP_PAUSE_MS, editNote, parseNote, redoNote, serializeNote, undoNote } from "@/lib/notepad";
import { panel } from "./fields";

/** How long after the last keystroke the note is written to storage. */
const SAVE_DELAY_MS = 500;

/** Edits that are always their own undo step, however fast they follow typing. */
const OWN_STEP = new Set(["insertFromPaste", "insertFromDrop", "deleteByCut", "deleteByDrag", "insertLineBreak"]);

/** A plain-text notepad kept in this browser (localStorage): saved as you type and when the
 *  page is hidden or left, with ten steps of undo and redo that survive a refresh. Nothing is
 *  sent anywhere. The history rules are in lib/notepad.ts. */
export function Notepad() {
  const [note, setNote] = useState<NoteState>(EMPTY_NOTE);
  const [status, setStatus] = useState<"saved" | "saving" | "blocked">("saved");

  const noteRef = useRef(note);
  noteRef.current = note;
  // Nothing is written before the stored note has been read, or an empty note would replace it.
  const restored = useRef(false);
  const savedRef = useRef(serializeNote(EMPTY_NOTE));
  const blocked = useRef(false);
  const lastEditAt = useRef(0);

  const save = useCallback(() => {
    if (!restored.current) return;
    const s = serializeNote(noteRef.current);
    if (s === savedRef.current) return;
    try {
      localStorage.setItem(NOTE_STORE_KEY, s);
      savedRef.current = s;
      blocked.current = false;
      setStatus("saved");
    } catch {
      // Private window, storage blocked or full: the notepad still works until the page closes.
      blocked.current = true;
      setStatus("blocked");
    }
  }, []);

  // Read the stored note once the page is in the browser (the server render has no storage).
  useEffect(() => {
    try {
      const stored = parseNote(localStorage.getItem(NOTE_STORE_KEY));
      if (stored) {
        savedRef.current = serializeNote(stored);
        setNote(stored);
      }
    } catch {
      blocked.current = true;
      setStatus("blocked");
    }
    restored.current = true;
  }, []);

  // Autosave shortly after the last change.
  useEffect(() => {
    if (!restored.current) return;
    if (serializeNote(note) === savedRef.current) {
      // Already stored: the note just read back, one from another tab, or an edit undone.
      if (!blocked.current) setStatus("saved");
      return;
    }
    if (!blocked.current) setStatus("saving");
    const timer = setTimeout(save, SAVE_DELAY_MS);
    return () => clearTimeout(timer);
  }, [note, save]);

  // Save at once when the page is hidden, left, or this card goes away (another calculator
  // tab), so the last words typed inside the autosave delay are not lost.
  useEffect(() => {
    const onHide = () => {
      if (document.visibilityState === "hidden") save();
    };
    document.addEventListener("visibilitychange", onHide);
    window.addEventListener("pagehide", save);
    return () => {
      document.removeEventListener("visibilitychange", onHide);
      window.removeEventListener("pagehide", save);
      save();
    };
  }, [save]);

  // The note changed in another tab of this browser: show that one, so neither tab
  // overwrites the other with an older copy.
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key !== NOTE_STORE_KEY || e.newValue === savedRef.current) return;
      const other = parseNote(e.newValue) ?? EMPTY_NOTE;
      savedRef.current = serializeNote(other);
      lastEditAt.current = 0;
      setNote(other);
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const onChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const now = Date.now();
    const ownStep = OWN_STEP.has((e.nativeEvent as InputEvent).inputType ?? "");
    const newStep = ownStep || now - lastEditAt.current > STEP_PAUSE_MS;
    // After a paste or a new line, the typing that follows starts its own step too.
    lastEditAt.current = ownStep ? 0 : now;
    const text = e.target.value;
    setNote((s) => editNote(s, text, newStep));
  };
  const undo = () => {
    lastEditAt.current = 0;
    setNote(undoNote);
  };
  const redo = () => {
    lastEditAt.current = 0;
    setNote(redoNote);
  };
  const clear = () => {
    lastEditAt.current = 0;
    setNote((s) => editNote(s, "", true));
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (!(e.ctrlKey || e.metaKey) || e.altKey) return;
    const key = e.key.toLowerCase();
    if (key === "z" && !e.shiftKey) {
      e.preventDefault();
      undo();
    } else if (key === "y" || (key === "z" && e.shiftKey)) {
      e.preventDefault();
      redo();
    }
  };

  const stepsText = (n: number) => `${n} step${n === 1 ? "" : "s"}`;
  const button = "rounded-md border px-2 py-1 text-xs font-semibold disabled:opacity-40";

  return (
    <div className="rounded-xl border p-4" style={panel}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-baseline gap-2">
          <h3 className="text-sm font-bold">Notes</h3>
          <span
            role="status"
            className="text-[0.7rem]"
            style={{ color: status === "blocked" ? "var(--mf-warning)" : "var(--mf-muted)" }}
            title={status === "blocked" ? "This browser is blocking storage (a private window, or storage is full). The note lasts until you close the page." : "Kept in this browser only."}
          >
            {status === "saved" ? "Saved" : status === "saving" ? "Saving..." : "Not saved"}
          </span>
        </div>
        <div className="flex items-center gap-1.5">
          <button type="button" onClick={undo} disabled={note.undo.length === 0} className={button} style={{ borderColor: "var(--mf-border)" }} title={`Undo (Ctrl+Z) · ${stepsText(note.undo.length)}`}>
            Undo
          </button>
          <button type="button" onClick={redo} disabled={note.redo.length === 0} className={button} style={{ borderColor: "var(--mf-border)" }} title={`Redo (Ctrl+Y) · ${stepsText(note.redo.length)}`}>
            Redo
          </button>
          <button type="button" onClick={clear} disabled={note.text === ""} className={button} style={{ borderColor: "var(--mf-border)", color: "var(--mf-muted)" }} title="Empty the note. Undo brings it back.">
            Clear
          </button>
        </div>
      </div>
      <textarea
        aria-label="Notes"
        value={note.text}
        onChange={onChange}
        onKeyDown={onKeyDown}
        rows={8}
        spellCheck={false}
        placeholder="Write anything. It saves as you type."
        className="mt-2 block min-h-[6rem] w-full resize-y rounded-lg border p-2 text-sm leading-relaxed outline-none focus:ring-2"
        style={{ borderColor: "var(--mf-border)", background: "var(--mf-bg, transparent)", color: "var(--mf-fg)" }}
      />
    </div>
  );
}
