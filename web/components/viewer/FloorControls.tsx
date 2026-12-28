"use client";

/**
 * ArchX3D — Choosing a floor
 * ==========================
 * One floor is current; its rooms are listed and it can be looked at alone, cut
 * open from above, or stood on.
 *
 * A select rather than a row of buttons or a slider: it holds three floors or
 * forty in the same space, finds one by typing its name, and says it aloud.
 */

import { Button, Select } from "@/components/ui";
import type { Floor, FloorView } from "@/lib/viewer/floors";
import { pluralise } from "@/lib/format";

export interface FloorSelectProps {
  readonly floors: readonly Floor[];
  readonly value: number;
  readonly onChange: (floor: number) => void;
}

/** The floors, top first, with a step up and down. */
export function FloorSelect({ floors, value, onChange }: FloorSelectProps) {
  return (
    <div className="flex items-center gap-1">
      <div className="min-w-0 flex-1">
        <Select
          size="sm"
          aria-label="Floor"
          value={String(value)}
          onChange={(event) => onChange(Number(event.target.value))}
        >
          {[...floors].reverse().map((floor) => (
            <option key={floor.index} value={floor.index}>
              {floor.label}
              {floor.rooms.length > 0 ? ` · ${pluralise(floor.rooms.length, "room")}` : ""}
            </option>
          ))}
        </Select>
      </div>
      <Button
        size="sm"
        variant="ghost"
        aria-label="Floor below"
        disabled={value <= 0}
        onClick={() => onChange(value - 1)}
      >
        Down
      </Button>
      <Button
        size="sm"
        variant="ghost"
        aria-label="Floor above"
        disabled={value >= floors.length - 1}
        onClick={() => onChange(value + 1)}
      >
        Up
      </Button>
    </div>
  );
}

export interface FloorControlsProps extends FloorSelectProps {
  readonly view: FloorView;
  readonly onView: (view: FloorView) => void;
  readonly onStand: () => void;
  /** On foot every floor is drawn: the one above is up the stairs. */
  readonly walking: boolean;
}

export function FloorControls({
  floors,
  value,
  onChange,
  view,
  onView,
  onStand,
  walking,
}: FloorControlsProps) {
  const modes = [
    { label: "All floors", pressed: view === null, set: null },
    {
      label: "Only this",
      pressed: view?.mode === "only",
      set: { mode: "only" as const, floor: value },
    },
    {
      label: "Up to this",
      pressed: view?.mode === "up-to",
      set: { mode: "up-to" as const, floor: value },
    },
  ];
  const canStand = (floors[value]?.rooms.length ?? 0) > 0;

  return (
    <div className="space-y-2">
      <FloorSelect floors={floors} value={value} onChange={onChange} />
      <div
        role="group"
        aria-label="Floors drawn"
        className="grid grid-cols-3 gap-0.5 rounded-lg border border-line bg-surface p-0.5"
      >
        {modes.map((mode) => (
          <button
            key={mode.label}
            type="button"
            aria-pressed={!walking && mode.pressed}
            disabled={walking}
            onClick={() => onView(mode.set)}
            className={[
              "rounded-md px-1 py-1.5 text-xs transition-colors focus-visible:ring-2 focus-visible:ring-focus focus-visible:outline-none disabled:opacity-50",
              !walking && mode.pressed
                ? "bg-accent-surface font-medium text-accent-text"
                : "text-secondary hover:text-primary",
            ].join(" ")}
          >
            {mode.label}
          </button>
        ))}
      </div>
      <Button size="sm" className="w-full" disabled={!canStand} onClick={onStand}>
        {walking ? "Go to this floor" : "Stand on this floor"}
      </Button>
      {walking && (
        <p className="text-[11px] leading-relaxed text-tertiary">
          Every floor is drawn while you walk.
        </p>
      )}
    </div>
  );
}
