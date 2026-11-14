import { describe, expect, it } from "vitest";

import { EMPTY_NOTE, MAX_STEPS, type NoteState, editNote, parseNote, redoNote, serializeNote, undoNote } from "./notepad";

/** Types each text as its own undo step. */
const steps = (texts: string[], from: NoteState = EMPTY_NOTE) => texts.reduce((s, t) => editNote(s, t, true), from);

describe("Notepad history", () => {
  it("undoes and redoes one step at a time", () => {
    const s = steps(["a", "ab", "abc"]);
    const u1 = undoNote(s);
    expect(u1.text).toBe("ab");
    expect(undoNote(u1).text).toBe("a");
    expect(redoNote(u1).text).toBe("abc");
    expect(redoNote(redoNote(u1)).text).toBe("abc"); // nothing more to redo
  });

  it("joins typing inside one burst into a single step", () => {
    let s = editNote(EMPTY_NOTE, "h", true);
    s = editNote(s, "he", false);
    s = editNote(s, "hey", false);
    expect(s.undo).toEqual([""]);
    expect(undoNote(s).text).toBe("");
    expect(redoNote(undoNote(s)).text).toBe("hey");
  });

  it("keeps ten steps: the eleventh undo does nothing, and the oldest step is the one dropped", () => {
    const texts = Array.from({ length: 15 }, (_, i) => `v${i + 1}`);
    let s = steps(texts);
    expect(s.undo).toHaveLength(MAX_STEPS);
    for (let i = 0; i < MAX_STEPS; i++) s = undoNote(s);
    expect(s.text).toBe("v5"); // v15 back ten steps
    expect(undoNote(s)).toBe(s);
    expect(s.redo).toHaveLength(MAX_STEPS);
    for (let i = 0; i < MAX_STEPS; i++) s = redoNote(s);
    expect(s.text).toBe("v15");
    expect(redoNote(s)).toBe(s);
  });

  it("drops redo once the note is edited after an undo", () => {
    const s = editNote(undoNote(steps(["a", "ab"])), "ax", true);
    expect(s.redo).toEqual([]);
    expect(redoNote(s)).toBe(s);
    expect(undoNote(s).text).toBe("a");
  });

  it("makes Clear undoable, and ignores an edit that changes nothing", () => {
    const s = steps(["keep me"]);
    expect(undoNote(editNote(s, "", true)).text).toBe("keep me");
    expect(editNote(s, "keep me", true)).toBe(s);
  });
});

describe("Notepad storage", () => {
  it("round-trips the note with its history", () => {
    const s = undoNote(steps(["a", "ab", "line one\nline two ₹"]));
    expect(parseNote(serializeNote(s))).toEqual(s);
  });

  it("reads nothing from a missing, corrupt or foreign value", () => {
    expect(parseNote(null)).toBeNull();
    expect(parseNote("")).toBeNull();
    expect(parseNote("{not json")).toBeNull();
    expect(parseNote("42")).toBeNull();
    expect(parseNote(JSON.stringify({ text: 5 }))).toBeNull();
  });

  it("repairs a damaged history instead of losing the text", () => {
    const long = Array.from({ length: 30 }, (_, i) => `t${i}`);
    const s = parseNote(JSON.stringify({ text: "note", undo: [...long, 7, null], redo: "oops" }))!;
    expect(s.text).toBe("note");
    expect(s.undo).toHaveLength(MAX_STEPS);
    expect(s.undo[MAX_STEPS - 1]).toBe("t29");
    expect(s.redo).toEqual([]);
  });
});
