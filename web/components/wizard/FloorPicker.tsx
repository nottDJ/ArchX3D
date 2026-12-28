"use client";

import { Button, Select } from "@/components/ui";
import { nextFloor, type FloorGroup } from "@/lib/floors";
import { pluralise } from "@/lib/format";

/** Shows every floor at once. */
export const ALL_FLOORS = "";

/**
 * Which floor the plan and the room list show.
 *
 * A native select, because a building can have forty floors: it scrolls, takes
 * typed letters and works on a phone. The buttons walk it a floor at a time.
 */
export function FloorPicker({
  groups,
  value,
  onChange,
}: {
  groups: FloorGroup[];
  value: string;
  onChange: (id: string) => void;
}) {
  const buildings = [...new Map(groups.map((g) => [g.building_id, g.building])).entries()];
  const up = nextFloor(groups, value, 1);
  const down = nextFloor(groups, value, -1);
  const shown = groups.find((g) => g.id === value);

  const options = (id: string) =>
    groups
      .filter((g) => g.building_id === id)
      .reverse()
      .map((g) => (
        <option key={g.id} value={g.id}>
          {g.label} · {pluralise(g.rooms.length, "room")}
        </option>
      ));

  return (
    <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Floor shown">
      <Select
        size="sm"
        aria-label="Floor shown"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className="w-64 max-w-full"
      >
        {buildings.length === 1
          ? options(buildings[0][0])
          : buildings.map(([id, name]) => (
              <optgroup key={id} label={name}>
                {options(id)}
              </optgroup>
            ))}
        <option value={ALL_FLOORS}>All floors, as drawn</option>
      </Select>
      <Button
        variant="secondary"
        size="sm"
        disabled={!down}
        onClick={() => down && onChange(down.id)}
        aria-label={down ? `Show the floor below, ${down.label}` : "Show the floor below"}
      >
        Floor below
      </Button>
      <Button
        variant="secondary"
        size="sm"
        disabled={!up}
        onClick={() => up && onChange(up.id)}
        aria-label={up ? `Show the floor above, ${up.label}` : "Show the floor above"}
      >
        Floor above
      </Button>
      {shown && shown.levels.length > 1 && (
        <p className="basis-full text-xs text-secondary">
          This plan is built {shown.levels.length} times. A change here is made on all of its
          floors.
        </p>
      )}
    </div>
  );
}
