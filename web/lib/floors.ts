/**
 * The storeys of a building, for lists and pickers.
 *
 * A tower can have forty of them, and one drawn plan can stand for nine. What a
 * person looks at and edits is a plan, so storeys that repeat one are shown as
 * a single entry that says which floors it is for.
 */

export interface LevelView {
  id: string;
  name: string;
  building_id: string;
  building: string;
  /** 0 is the ground floor, negative below it. */
  index: number;
  elevation: number;
  /** The storey this one is a copy of. */
  repeats?: string | null;
  /** The file it was drawn in, for a building issued as several. */
  drawing?: string | null;
  rooms: string[];
}

export interface FloorGroup {
  /** The storey that was drawn. */
  id: string;
  label: string;
  building_id: string;
  building: string;
  index: number;
  /** Every storey this plan is for, lowest first. */
  levels: LevelView[];
  rooms: string[];
}

const ORDINALS = [
  "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth",
  "tenth", "eleventh", "twelfth",
];

/** The number in a storey's name, or `null` for one that has none. */
export function storeyNumber(name: string): number | null {
  const words = name.trim().toLowerCase();
  const ordinal = ORDINALS.indexOf(words.replace(/ (floor|level|storey)$/, ""));
  if (ordinal >= 0) return ordinal + 1;
  const written = /^(?:level|floor|storey)?\s*(\d{1,3})(?:st|nd|rd|th)?(?:\s+(?:floor|level|storey))?$/.exec(words);
  return written ? Number(written[1]) : null;
}

/** `Floors 1–9`, `Floors 2, 4, 6`, or the names when they have no numbers. */
export function groupName(names: readonly string[]): string {
  if (names.length === 1) return names[0];
  const numbers = names.map(storeyNumber);
  if (numbers.some((n) => n === null)) {
    return names.length === 2 ? names.join(" and ") : `${names[0]} to ${names[names.length - 1]}`;
  }
  // Runs of neighbours: 1, 2, 3, 5 reads "1–3, 5".
  const runs: number[][] = [];
  for (const n of numbers as number[]) {
    const run = runs[runs.length - 1];
    if (run && n === run[run.length - 1] + 1) run.push(n);
    else runs.push([n]);
  }
  return `Floors ${runs
    .map((run) => (run.length > 2 ? `${run[0]}–${run[run.length - 1]}` : run.join(", ")))
    .join(", ")}`;
}

/** One entry per drawn plan, lowest first within each building. */
export function floorGroups(levels: readonly LevelView[] | null | undefined): FloorGroup[] {
  const groups = new Map<string, FloorGroup>();
  const order: FloorGroup[] = [];
  const all = levels ?? [];
  for (const level of all) {
    if (level.repeats && all.some((l) => l.id === level.repeats)) continue;
    const group: FloorGroup = {
      id: level.id, label: level.name, building_id: level.building_id,
      building: level.building, index: level.index, levels: [level], rooms: level.rooms,
    };
    groups.set(level.id, group);
    order.push(group);
  }
  for (const level of all) {
    const group = level.repeats ? groups.get(level.repeats) : undefined;
    if (group) group.levels.push(level);
  }
  for (const group of order) {
    group.levels.sort((a, b) => a.index - b.index);
    if (group.levels.length > 1) {
      group.label = `${groupName(group.levels.map((l) => l.name))} (same plan)`;
    }
  }
  const buildings = [...new Set(order.map((g) => g.building_id))];
  return order.sort(
    (a, b) =>
      buildings.indexOf(a.building_id) - buildings.indexOf(b.building_id) || a.index - b.index,
  );
}

/** The floor above (`+1`) or below (`-1`) in the same building, if there is one. */
export function nextFloor(
  groups: readonly FloorGroup[],
  id: string | null,
  by: 1 | -1,
): FloorGroup | null {
  const at = groups.findIndex((g) => g.id === id);
  const next = groups[at + by];
  return at >= 0 && next && next.building_id === groups[at].building_id ? next : null;
}
