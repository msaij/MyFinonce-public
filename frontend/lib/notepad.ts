/**
 * The Calculator page's notepad: the note's text with its own undo and redo history, and how
 * it is kept in this browser. The browser's built-in undo cannot be capped or saved, and is
 * unreliable on a text box React controls, so the history lives here as plain data.
 */

/** How many steps back, and how many forward, the notepad remembers. */
export const MAX_STEPS = 10;

/** A burst of typing is one undo step; a pause this long ends it. */
export const STEP_PAUSE_MS = 1000;

export const NOTE_STORE_KEY = "mf-calculator-notepad-v1";

export interface NoteState {
  text: string;
  /** Earlier texts, oldest first; the last one is what Undo brings back. */
  undo: string[];
  /** Texts undone, oldest first; the last one is what Redo brings back. */
  redo: string[];
}

export const EMPTY_NOTE: NoteState = { text: "", undo: [], redo: [] };

/** The note after an edit. `newStep` says the edit starts a new undo step (typing resumed
 *  after a pause, a paste, a cut, Clear); otherwise it joins the step being typed. Any edit
 *  drops what could be redone, as in every editor. */
export function editNote(state: NoteState, text: string, newStep: boolean): NoteState {
  if (text === state.text) return state;
  return {
    text,
    undo: newStep ? [...state.undo, state.text].slice(-MAX_STEPS) : state.undo,
    redo: [],
  };
}

export function undoNote(state: NoteState): NoteState {
  if (state.undo.length === 0) return state;
  return {
    text: state.undo[state.undo.length - 1],
    undo: state.undo.slice(0, -1),
    redo: [...state.redo, state.text].slice(-MAX_STEPS),
  };
}

export function redoNote(state: NoteState): NoteState {
  if (state.redo.length === 0) return state;
  return {
    text: state.redo[state.redo.length - 1],
    undo: [...state.undo, state.text].slice(-MAX_STEPS),
    redo: state.redo.slice(0, -1),
  };
}

export function serializeNote(state: NoteState): string {
  return JSON.stringify(state);
}

/** The note a stored string holds, or null when it is missing or not a note. Histories
 *  longer than the limit (a hand-edited or older value) are cut to it. */
export function parseNote(raw: string | null | undefined): NoteState | null {
  if (!raw) return null;
  let v: unknown;
  try {
    v = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!v || typeof v !== "object") return null;
  const s = v as Record<string, unknown>;
  if (typeof s.text !== "string") return null;
  const texts = (x: unknown) => (Array.isArray(x) ? x.filter((t): t is string => typeof t === "string").slice(-MAX_STEPS) : []);
  return { text: s.text, undo: texts(s.undo), redo: texts(s.redo) };
}
