/**
 * The drawings of a building issued as one file per floor.
 *
 * The server reads each file and says which floor it is and how it knows. These
 * are the corrections a person makes before the drawing is analysed. Storeys
 * are numbers here as on the server: 0 is the ground floor, -1 the basement,
 * 0.5 a mezzanine and 99 the roof.
 */

export interface DrawingFloor {
  key: number;
  name: string;
}

export interface DrawingView {
  /** Its name in the project folder, which identifies it. */
  filename: string;
  /** Its name as it was uploaded. */
  name: string;
  bytes: number;
  unit: string | null;
  size: [number, number];
  rooms: number;
  /** `plan`, or what it is instead: `elevation`, `section`, `none`... */
  kind: string;
  status: "used" | "left out" | "problem";
  /** Why it is left out, or what has to be settled. */
  reason: string | null;
  /** More than one when one plan stands for several storeys. */
  floors: DrawingFloor[];
  source: "title" | "layer" | "file name" | "order" | "you" | null;
  notes: string[];
  /** False when its own titles name several floors, which only it can order. */
  movable: boolean;
  /** The user chose its floors. */
  chosen: boolean;
  include: boolean | null;
}

/** One drawing as `PUT /drawings` takes it; `null` leaves a thing to the drawing. */
export interface DrawingChoice {
  filename: string;
  floors: number[] | null;
  include: boolean | null;
}

export const ROOF = 99;
/** Highest storey offered. The server accepts up to this one and the roof. */
export const TOP_STOREY = 60;

const ORDINALS = [
  "Ground", "First", "Second", "Third", "Fourth", "Fifth", "Sixth", "Seventh", "Eighth",
  "Ninth", "Tenth", "Eleventh", "Twelfth",
];

/** A storey's name, as the server names it. */
export function storeyName(key: number): string {
  if (key >= ROOF) return "Roof";
  if (key === -0.5) return "Lower ground floor";
  if (key === 0.5) return "Mezzanine";
  if (key < 0) return key === -1 ? "Basement" : `Basement ${-key}`;
  return ORDINALS[key] ? `${ORDINALS[key]} floor` : `Level ${key} floor`;
}

/** Storeys a drawing can be given, top first. */
export const STOREYS: readonly DrawingFloor[] = [
  ROOF,
  ...Array.from({ length: TOP_STOREY }, (_, n) => TOP_STOREY - n),
  0.5, 0, -0.5, -1, -2, -3, -4,
].map((key) => ({ key, name: storeyName(key) }));

/** `First floor`, or `First to ninth floor` for a plan that stands for several. */
export function floorsText(floors: readonly DrawingFloor[]): string {
  if (floors.length === 0) return "Floor not settled";
  if (floors.length === 1) return floors[0].name;
  const whole = floors.every((f, n) => n === 0 || f.key === floors[n - 1].key + 1);
  if (!whole) return floors.map((f) => f.name).join(", ");
  const last = floors[floors.length - 1].name;
  return `${floors[0].name.replace(/ floor$/, "")} to ${last.charAt(0).toLowerCase()}${last.slice(1)}`;
}

const SOURCES: Record<NonNullable<DrawingView["source"]>, string> = {
  title: "from the title in the drawing",
  layer: "from the drawing's layers",
  "file name": "from the file name",
  order: "from the order of the files",
  you: "set by you",
};

export function sourceText(drawing: Pick<DrawingView, "source" | "floors">): string | null {
  return drawing.source && drawing.floors.length > 0 ? SOURCES[drawing.source] : null;
}

/** The drawings as they are, ready to send back with one thing changed. */
export function choices(drawings: readonly DrawingView[]): DrawingChoice[] {
  return drawings.map((d) => ({
    filename: d.filename,
    floors: d.chosen ? d.floors.map((f) => f.key) : null,
    include: d.include,
  }));
}

function range(from: number, count: number): number[] {
  return Array.from({ length: count }, (_, n) => from + n);
}

/**
 * Swap a drawing with the one above (`+1`) or below (`-1`) it.
 *
 * Two single floors change names with each other. Around a plan that stands for
 * several storeys the floors are dealt out again from the bottom, so moving a
 * nine-storey plan under a one-storey one leaves no gap.
 */
export function moveDrawing(
  drawings: readonly DrawingView[],
  filename: string,
  by: 1 | -1,
): DrawingChoice[] {
  const stack = movableStack(drawings);
  const from = stack.findIndex((d) => d.filename === filename);
  const to = from + by;
  const next = choices(drawings);
  if (from < 0 || to < 0 || to >= stack.length) return next;
  const [a, b] = by > 0 ? [stack[from], stack[to]] : [stack[to], stack[from]];
  // `a` stands below `b` now, and will stand above it.
  const low = a.floors[0].key;
  let floorsOfB = b.floors.map((f) => f.key);
  let floorsOfA = a.floors.map((f) => f.key);
  if (a.floors.length === 1 && b.floors.length === 1) {
    [floorsOfA, floorsOfB] = [floorsOfB, floorsOfA];
  } else {
    floorsOfB = range(low, b.floors.length);
    floorsOfA = range(low + b.floors.length, a.floors.length);
  }
  for (const choice of next) {
    if (choice.filename === a.filename) choice.floors = floorsOfA;
    if (choice.filename === b.filename) choice.floors = floorsOfB;
  }
  return next;
}

/** Drawings whose place can be changed, bottom floor first. */
export function movableStack(drawings: readonly DrawingView[]): DrawingView[] {
  return drawings
    .filter((d) => d.movable && d.status === "used" && d.floors.length > 0)
    .sort((a, b) => a.floors[0].key - b.floors[0].key);
}

/**
 * Give a drawing a floor. The drawing that had it takes the one given up, so
 * that correcting two files that were mixed up is one step and not three.
 */
export function chooseFloors(
  drawings: readonly DrawingView[],
  filename: string,
  floors: number[],
): DrawingChoice[] {
  const chosen = drawings.find((d) => d.filename === filename);
  const next = choices(drawings);
  for (const choice of next) {
    if (choice.filename === filename) choice.floors = floors;
  }
  if (chosen && floors.length === 1 && chosen.floors.length === 1) {
    const holders = drawings.filter(
      (d) => d.filename !== filename && d.movable && d.status === "used" &&
        d.floors.length === 1 && d.floors[0].key === floors[0],
    );
    for (const choice of next) {
      if (holders.length === 1 && choice.filename === holders[0].filename && chosen.status === "used") {
        choice.floors = [chosen.floors[0].key];
      }
    }
  }
  return next;
}

/** Last storey a plan can be repeated up to, given where it starts. */
export function repeatChoices(from: number): DrawingFloor[] {
  if (!Number.isInteger(from) || from < 1 || from >= TOP_STOREY) return [];
  return range(from + 1, TOP_STOREY - from).map((key) => ({ key, name: storeyName(key) }));
}

export function withInclude(
  drawings: readonly DrawingView[],
  filename: string,
  include: boolean | null,
): DrawingChoice[] {
  return choices(drawings).map((c) => (c.filename === filename ? { ...c, include } : c));
}

export function without(drawings: readonly DrawingView[], filename: string): DrawingChoice[] {
  return choices(drawings).filter((c) => c.filename !== filename);
}
