/**
 * Which plans on the sheet are floors of which building.
 *
 * The reconstruction decides this from the drawing's own titles, and says when
 * it had to guess. These are the moves a person makes to correct it. A stack is
 * a list of plan ids, bottom floor first, as the engine takes it.
 */

export interface FloorPlanView {
  /** The engine's id for the plan, stable for one drawing. */
  id: string;
  name: string;
  /** The drawing text that named it, when one did. */
  title: string | null;
  designation: string;
  /** `estimated` when the drawing does not state this floor's level. */
  elevation_source: string;
  elevation: number;
  rooms: number;
  size: [number, number];
  /** The file it was drawn in, for a building issued as several. */
  drawing?: string | null;
  /** The storeys that repeat this plan, besides the one it names. */
  copies?: Array<{ name: string; elevation: number }>;
  /** Outer rings, in metres, for a thumbnail. */
  outline: [number, number][][];
}

export interface FloorsView {
  /** `assumed` when the drawing leaves the order open. */
  settled: boolean;
  message: string | null;
  plans: FloorPlanView[];
  buildings: string[][];
}

export type Stacks = string[][];

export function sameStacks(a: Stacks, b: Stacks): boolean {
  const key = (stacks: Stacks) => stacks.map((s) => s.join(">")).sort().join("|");
  return key(a) === key(b);
}

/** Swap a plan with the one above (`+1`) or below (`-1`) it in its building. */
export function movePlan(stacks: Stacks, id: string, by: 1 | -1): Stacks {
  return stacks.map((stack) => {
    const from = stack.indexOf(id);
    const to = from + by;
    if (from < 0 || to < 0 || to >= stack.length) return stack;
    const next = [...stack];
    [next[from], next[to]] = [next[to], next[from]];
    return next;
  });
}

/** Put a plan at position `to` of its own building, 0 being the bottom floor. */
export function placePlan(stacks: Stacks, id: string, to: number): Stacks {
  return stacks.map((stack) => {
    if (!stack.includes(id) || to < 0 || to >= stack.length) return stack;
    const without = stack.filter((plan) => plan !== id);
    return [...without.slice(0, to), id, ...without.slice(to)];
  });
}

/** Put a plan on top of building `target`, or in one of its own (`-1`). */
export function assignPlan(stacks: Stacks, id: string, target: number): Stacks {
  if (target >= 0 && stacks[target]?.includes(id)) return stacks;
  const without = stacks.map((stack) => stack.filter((plan) => plan !== id));
  const next = target < 0 ? [...without, [id]] : without.map((s, i) => (i === target ? [...s, id] : s));
  return next.filter((stack) => stack.length > 0);
}
