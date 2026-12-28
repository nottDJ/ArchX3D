"use client";

/**
 * ArchX3D — The doors and windows list
 * ====================================
 * Every door and window that opens, as a switch, with all of them at once at
 * the top. Clicking a leaf in the model does the same thing; this is the way
 * to it without a pointer, and the only one a screen reader has, since nothing
 * inside the canvas can be read.
 *
 * Named by the rooms each one joins, because "Door 14" tells nobody which.
 */

import { useMemo, useSyncExternalStore } from "react";

import type { Floor } from "@/lib/viewer/floors";
import { FloorSelect } from "./FloorControls";

import { Button } from "@/components/ui";
import { openingName, openingsByStorey, type Openings } from "@/lib/viewer/openings";
import type { RoomInfo } from "@/types/viewer";
import { CloseIcon } from "./icons";

export interface OpeningsPanelProps {
  readonly open: boolean;
  readonly openings: Openings | null;
  readonly rooms: readonly RoomInfo[];
  /** Height of the model's lowest point, which room elevations are measured from. */
  readonly base: number;
  readonly floors: readonly Floor[];
  /** The floor whose doors and windows are listed. */
  readonly floor: number;
  readonly onFloor: (floor: number) => void;
  readonly onClose: () => void;
}

export function OpeningsPanel({ open, openings, ...rest }: OpeningsPanelProps) {
  if (!open || !openings) return null;
  return <Panel openings={openings} {...rest} />;
}

function Panel({
  openings,
  rooms,
  base,
  floors,
  floor,
  onFloor,
  onClose,
}: Omit<OpeningsPanelProps, "open" | "openings"> & { readonly openings: Openings }) {
  useSyncExternalStore(openings.subscribe, openings.getVersion, openings.getVersion);

  // Named by the rooms either side, which takes a search each: a floor's worth
  // at a time, among that floor's rooms.
  const storeys = useMemo(() => openingsByStorey(openings.list, floors), [openings, floors]);
  const listed = useMemo(() => {
    const several = floors.length > 1;
    const list = several
      ? (storeys.find((storey) => storey.floor === floor)?.openings ?? [])
      : openings.list;
    const near = several ? (floors[floor]?.rooms ?? []) : rooms;
    return list.map((opening) => ({ opening, name: openingName(opening, near, base) }));
  }, [openings, storeys, floors, floor, rooms, base]);

  const total = openings.list.length;
  const openCount = openings.openCount;

  return (
    <aside
      aria-label="Doors and windows"
      className="scroll-slim pointer-events-auto absolute top-0 bottom-0 left-0 z-30 w-[min(17rem,100vw)] overflow-y-auto border-r border-line bg-raised/95 backdrop-blur-xl"
    >
      <header className="sticky top-0 z-10 border-b border-line-subtle bg-raised/95 px-4 py-4 backdrop-blur-xl">
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold text-primary">Doors and windows</h2>
            <p role="status" className="mt-0.5 font-mono text-[10px] text-tertiary tabular-nums">
              {openCount} of {total} open
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close doors and windows list"
            className="flex h-7 w-7 items-center justify-center rounded-lg text-tertiary transition-colors hover:bg-surface-hover hover:text-primary focus-visible:ring-2 focus-visible:ring-focus focus-visible:outline-none"
          >
            <CloseIcon className="h-4 w-4" />
          </button>
        </div>
        {floors.length > 1 && (
          <div className="mt-3">
            <FloorSelect floors={floors} value={floor} onChange={onFloor} />
          </div>
        )}
        <div className="mt-3 grid grid-cols-2 gap-2">
          <Button size="sm" onClick={() => openings.setAll(true)} disabled={openCount === total}>
            Open all
          </Button>
          <Button size="sm" onClick={() => openings.setAll(false)} disabled={openCount === 0}>
            Close all
          </Button>
        </div>
      </header>

      {listed.length === 0 && (
        <p className="px-5 py-4 text-xs text-tertiary">Nothing on this floor opens.</p>
      )}
          <ul className="p-2">
            {listed.map(({ opening, name }) => (
              <li key={opening.key}>
                <button
                  type="button"
                  role="switch"
                  aria-checked={opening.open}
                  onClick={() => openings.toggle(opening)}
                  className="flex w-full items-center justify-between gap-3 rounded-xl px-3 py-2 text-left transition-colors hover:bg-surface-hover focus-visible:ring-2 focus-visible:ring-focus focus-visible:outline-none"
                >
                  <span className="min-w-0">
                    <span className="block truncate text-[13px] font-medium text-primary">
                      {name.place ?? name.type}
                    </span>
                    <span className="mt-0.5 block text-[11px] text-tertiary">
                      {name.place && name.type}
                      {opening.assumed && (name.place ? " · opening side assumed" : "Opening side assumed")}
                    </span>
                  </span>
                  {/* The switch already says this to a screen reader. */}
                  <span
                    aria-hidden
                    className={[
                      "shrink-0 text-[11px]",
                      opening.open ? "text-accent-text" : "text-tertiary",
                    ].join(" ")}
                  >
                    {opening.open ? "Open" : "Closed"}
                  </span>
                </button>
              </li>
            ))}
          </ul>
    </aside>
  );
}
