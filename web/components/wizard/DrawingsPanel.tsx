"use client";

import { useId, useState } from "react";

import { Alert, Badge, Button, Select } from "@/components/ui";
import {
  STOREYS,
  chooseFloors,
  floorsText,
  movableStack,
  moveDrawing,
  repeatChoices,
  sourceText,
  withInclude,
  without,
  type DrawingChoice,
  type DrawingView,
} from "@/lib/drawings";
import { pluralise } from "@/lib/format";

export interface DrawingsPanelProps {
  drawings: DrawingView[];
  busy: boolean;
  /** Whether one drawing can stand for several storeys. */
  canRepeat: boolean;
  onChange: (drawings: DrawingChoice[]) => void;
}

/**
 * The drawings of a building issued as one file per floor.
 *
 * Listed top floor first, the way a building stands. Each says which floor it
 * is and how that is known, so that a wrong guess is seen here and not in a
 * finished model. Files that are not floor plans stay listed with the reason.
 */
export function DrawingsPanel({ drawings, busy, canRepeat, onChange }: DrawingsPanelProps) {
  const headingId = useId();
  const [announcement, setAnnouncement] = useState("");
  const stack = movableStack(drawings);
  const used = drawings.filter((d) => d.status === "used").reverse();
  const open = drawings.filter((d) => d.status === "problem");
  const out = drawings.filter((d) => d.status === "left out");

  const change = (next: DrawingChoice[], said: string) => {
    setAnnouncement(said);
    onChange(next);
  };

  const row = (drawing: DrawingView) => {
    const at = stack.findIndex((d) => d.filename === drawing.filename);
    const from = drawing.floors[0]?.key;
    const to = drawing.floors[drawing.floors.length - 1]?.key;
    // Files with nothing readable in them have no floor to choose.
    const pickable = drawing.movable && drawing.kind !== "none";
    return (
      <li key={drawing.filename} className="flex flex-col gap-3 p-3 sm:flex-row sm:items-start">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <p className="text-sm font-medium text-primary">{floorsText(drawing.floors)}</p>
            {drawing.status === "problem" && <Badge tone="warning">Needs a decision</Badge>}
          </div>
          <p className="mt-0.5 font-mono text-xs break-all text-secondary">{drawing.name}</p>
          <p className="mt-0.5 text-xs text-tertiary">{facts(drawing)}</p>
          {drawing.status === "problem" && drawing.reason && (
            <p className="mt-1.5 text-xs leading-relaxed text-warning-text">{drawing.reason}</p>
          )}
          {drawing.notes.map((note) => (
            <p key={note} className="mt-1.5 text-xs leading-relaxed text-secondary">
              {note}
            </p>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-1 sm:justify-end">
          {pickable && (
            <Select
              size="sm"
              aria-label={`Floor of ${drawing.name}`}
              value={from === undefined ? "" : String(from)}
              disabled={busy}
              className="w-40"
              onChange={(event) => {
                const key = Number(event.target.value);
                change(
                  chooseFloors(drawings, drawing.filename, [key]),
                  `${drawing.name} is now ${STOREYS.find((s) => s.key === key)?.name}`,
                );
              }}
            >
              {from === undefined && <option value="">Choose a floor</option>}
              {STOREYS.map((storey) => (
                <option key={storey.key} value={storey.key}>
                  {storey.name}
                </option>
              ))}
            </Select>
          )}
          {pickable && canRepeat && from !== undefined && repeatChoices(from).length > 0 && (
            <Select
              size="sm"
              aria-label={`Last floor ${drawing.name} is repeated for`}
              value={drawing.floors.length > 1 ? String(to) : ""}
              disabled={busy}
              className="w-44"
              onChange={(event) => {
                const last = event.target.value === "" ? from : Number(event.target.value);
                change(
                  chooseFloors(
                    drawings,
                    drawing.filename,
                    Array.from({ length: last - from + 1 }, (_, n) => from + n),
                  ),
                  last === from
                    ? `${drawing.name} is for one floor`
                    : `${drawing.name} is repeated up to ${STOREYS.find((s) => s.key === last)?.name}`,
                );
              }}
            >
              <option value="">This floor only</option>
              {repeatChoices(from).map((storey) => (
                <option key={storey.key} value={storey.key}>
                  Same up to {storey.key}
                </option>
              ))}
            </Select>
          )}
          {at >= 0 && stack.length > 1 && (
            <>
              <Button
                variant="ghost"
                size="sm"
                disabled={busy || at === stack.length - 1}
                aria-label={`Move ${drawing.name} up a floor`}
                onClick={() =>
                  change(moveDrawing(drawings, drawing.filename, 1), `${drawing.name} moved up`)
                }
              >
                Up
              </Button>
              <Button
                variant="ghost"
                size="sm"
                disabled={busy || at === 0}
                aria-label={`Move ${drawing.name} down a floor`}
                onClick={() =>
                  change(moveDrawing(drawings, drawing.filename, -1), `${drawing.name} moved down`)
                }
              >
                Down
              </Button>
            </>
          )}
          {remove(drawing)}
        </div>
      </li>
    );
  };

  const remove = (drawing: DrawingView) => (
    <Button
      variant="ghost"
      size="sm"
      disabled={busy || drawings.length === 1}
      aria-label={`Remove ${drawing.name}`}
      onClick={() =>
        change(without(drawings, drawing.filename), `${drawing.name} removed`)
      }
    >
      Remove
    </Button>
  );

  return (
    <section aria-labelledby={headingId} className="space-y-3">
      <div>
        <h2 id={headingId} className="text-sm font-semibold text-primary">
          {pluralise(drawings.length, "drawing")}, one building
        </h2>
        <p className="mt-0.5 text-sm leading-relaxed text-secondary">
          Check that each file is on the right floor. The top floor is listed first.
        </p>
      </div>

      {open.length > 0 && (
        <Alert
          tone="warning"
          title={`${pluralise(open.length, "drawing")} ${open.length === 1 ? "needs" : "need"} a decision before you go on`}
        >
          <ul className="mt-1 divide-y divide-warning-border">{open.map(row)}</ul>
        </Alert>
      )}

      {used.length > 0 && (
        <ol
          aria-label="Floors, top floor first"
          className="divide-y divide-line-subtle rounded-lg border border-line bg-surface"
        >
          {used.map(row)}
        </ol>
      )}

      {out.length > 0 && (
        <div className="rounded-lg border border-line-subtle bg-surface">
          <h3 className="px-3 pt-3 text-xs font-medium text-secondary">Not used</h3>
          <ul className="divide-y divide-line-subtle">
            {out.map((drawing) => (
              <li
                key={drawing.filename}
                className="flex flex-col gap-2 p-3 sm:flex-row sm:items-center"
              >
                <div className="min-w-0 flex-1">
                  <p className="font-mono text-xs break-all text-secondary">{drawing.name}</p>
                  <p className="mt-0.5 text-xs text-tertiary">{drawing.reason}</p>
                </div>
                <div className="flex gap-1">
                  {drawing.kind !== "none" && !/same file/.test(drawing.reason ?? "") && (
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={busy}
                      aria-label={`Use ${drawing.name} as a floor`}
                      onClick={() =>
                        change(
                          withInclude(drawings, drawing.filename, drawing.kind === "plan" ? null : true),
                          `${drawing.name} is used as a floor`,
                        )
                      }
                    >
                      Use as a floor
                    </Button>
                  )}
                  {remove(drawing)}
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      <p className="sr-only" role="status">
        {announcement}
      </p>
    </section>
  );
}

function facts(drawing: DrawingView): string {
  const known = sourceText(drawing);
  return [
    known && `Floor ${known}`,
    drawing.rooms > 0 && pluralise(drawing.rooms, "room"),
    drawing.size[0] > 0 && `${drawing.size[0].toFixed(1)} × ${drawing.size[1].toFixed(1)} m`,
    drawing.unit && `drawn in ${drawing.unit}`,
  ]
    .filter(Boolean)
    .join(" · ");
}
