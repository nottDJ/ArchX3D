"use client";

import { useId, useState } from "react";

import { Button, Select, cn } from "@/components/ui";
import { groupName } from "@/lib/floors";
import {
  assignPlan,
  movePlan,
  placePlan,
  sameStacks,
  type FloorPlanView,
  type FloorsView,
  type Stacks,
} from "@/lib/storeys";

export interface FloorsPanelProps {
  floors: FloorsView;
  busy: boolean;
  /** Read the drawing again with these stacks, bottom floor first. */
  onApply: (stacks: Stacks) => void;
}

/** Above this many floors a stack scrolls, and a floor is chosen, not stepped to. */
const TALL = 6;

/**
 * Which plans are floors of which building.
 *
 * A sheet often draws every floor side by side and does not say how they
 * stack. Shown top floor first, the way a building stands.
 */
export function FloorsPanel({ floors, busy, onApply }: FloorsPanelProps) {
  const [stacks, setStacks] = useState<Stacks>(floors.buildings);
  const [announcement, setAnnouncement] = useState("");
  const headingId = useId();
  const plans = new Map(floors.plans.map((plan) => [plan.id, plan]));
  const changed = !sameStacks(stacks, floors.buildings);
  const canConfirm = changed || !floors.settled;
  const assumed = floors.plans.some((plan) => plan.elevation_source === "estimated");

  const change = (next: Stacks, said: string) => {
    setStacks(next);
    setAnnouncement(said);
  };

  return (
    <section
      aria-labelledby={headingId}
      className={`rounded-xl border p-4 ${
        floors.settled ? "border-line bg-surface" : "border-warning-border bg-warning-surface"
      }`}
    >
      <h3 id={headingId} className="text-sm font-semibold text-primary">
        {floors.settled ? "Floors" : "Check how the floors stack"}
      </h3>
      <p className="mt-1 text-sm leading-relaxed text-secondary">
        {floors.message ??
          "How the plans stack into buildings. Change it if the drawing was misread."}
      </p>

      <div className={cn("mt-4 grid gap-4", stacks.length > 1 && "xl:grid-cols-2")}>
        {stacks.map((stack, building) => (
          <div key={stack.join("-")} className="rounded-lg border border-line bg-raised p-3">
            <h4 className="text-[13px] font-medium text-secondary">Building {building + 1}</h4>
            <ol
              className={cn(
                "mt-2 space-y-2",
                // A tower's worth of floors must not push the plan off the page.
                stack.length > TALL && "scroll-slim max-h-96 overflow-y-auto pr-1",
              )}
              // Focusable so that it scrolls by keyboard.
              tabIndex={stack.length > TALL ? 0 : undefined}
              aria-label={`Building ${building + 1}, top floor first`}
            >
              {[...stack].reverse().map((id) => {
                const plan = plans.get(id);
                if (!plan) return null;
                const at = stack.indexOf(id);
                const label = floorLabel(plan);
                return (
                  <li key={id} className="flex flex-wrap items-center gap-3">
                    <Outline plan={plan} />
                    <div className="min-w-44 flex-1">
                      <p className="truncate text-sm text-primary" title={label}>{label}</p>
                      {plan.copies && plan.copies.length > 0 && (
                        <p className="text-xs text-secondary">
                          {groupName([plan.name, ...plan.copies.map((c) => c.name)])} (same plan)
                        </p>
                      )}
                      <p className="text-xs text-tertiary">
                        {/* What it is called follows from its place, so a
                            changed order has no names until it is applied. */}
                        {!changed && plan.name && !plan.copies?.length && `${plan.name} · `}
                        {plan.size[0].toFixed(1)} × {plan.size[1].toFixed(1)} m, {plan.rooms}{" "}
                        {plan.rooms === 1 ? "room" : "rooms"}
                      </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-1">
                      {stack.length > TALL && (
                        <Select
                          size="sm"
                          aria-label={`Position of ${label}, counted from the bottom`}
                          value={String(at)}
                          disabled={busy}
                          onChange={(event) => {
                            const to = Number(event.target.value);
                            change(
                              placePlan(stacks, id, to),
                              `${label} moved to position ${to + 1} from the bottom`,
                            );
                          }}
                        >
                          {stack.map((_, index) => (
                            <option key={index} value={index}>
                              {index + 1} of {stack.length}
                            </option>
                          ))}
                        </Select>
                      )}
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={busy || at === stack.length - 1}
                        aria-label={`Move ${label} up a floor`}
                        onClick={() => change(movePlan(stacks, id, 1), `${label} moved up`)}
                      >
                        Up
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={busy || at === 0}
                        aria-label={`Move ${label} down a floor`}
                        onClick={() => change(movePlan(stacks, id, -1), `${label} moved down`)}
                      >
                        Down
                      </Button>
                      <Select
                        size="sm"
                        aria-label={`Building for ${label}`}
                        value={String(building)}
                        disabled={busy}
                        onChange={(event) => {
                          const target = Number(event.target.value);
                          change(
                            assignPlan(stacks, id, target),
                            target < 0
                              ? `${label} is now a separate building`
                              : `${label} moved to the top of another building`,
                          );
                        }}
                      >
                        {stacks.map((_, index) => (
                          <option key={index} value={index}>
                            Building {index + 1}
                          </option>
                        ))}
                        {stack.length > 1 && <option value={-1}>Separate building</option>}
                      </Select>
                    </div>
                  </li>
                );
              })}
            </ol>
          </div>
        ))}
      </div>

      {assumed && (
        <p className="mt-3 text-sm text-secondary">
          The drawing does not state every floor&apos;s height, so the storey height in the drawing
          settings was used. Set it there if you know it.
        </p>
      )}

      <div className="mt-4 flex flex-wrap items-center gap-3">
        <Button
          variant={canConfirm ? "primary" : "secondary"}
          size="sm"
          disabled={busy || !canConfirm}
          loading={busy}
          onClick={() => onApply(stacks)}
        >
          {changed ? "Apply floor order" : "Confirm floor order"}
        </Button>
        {changed && (
          <Button
            variant="ghost"
            size="sm"
            disabled={busy}
            onClick={() => change(floors.buildings, "Floor order reset")}
          >
            Reset
          </Button>
        )}
        {canConfirm && (
          <p className="text-xs text-tertiary">Reads the drawing again and refurnishes the rooms.</p>
        )}
      </div>
      <p className="sr-only" role="status">
        {announcement}
      </p>
    </section>
  );
}

/** What the drawing calls a plan. Not a floor's name, which its place decides. */
function floorLabel(plan: FloorPlanView): string {
  return plan.title ?? plan.drawing ?? `Plan ${plan.id.replace(/^s/, "")}`;
}

function Outline({ plan }: { plan: FloorPlanView }) {
  const points = plan.outline.flat();
  if (points.length === 0) return <span aria-hidden className="h-10 w-16 shrink-0" />;
  const xs = points.map((p) => p[0]);
  const ys = points.map((p) => p[1]);
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const pad = 0.04 * Math.max(x1 - x0, y1 - y0, 1);
  return (
    <svg
      aria-hidden
      viewBox={`${x0 - pad} ${-y1 - pad} ${x1 - x0 + 2 * pad} ${y1 - y0 + 2 * pad}`}
      className="h-10 w-16 shrink-0 text-secondary"
    >
      {plan.outline.map((ring, index) => (
        <polygon
          key={index}
          points={ring.map(([x, y]) => `${x},${-y}`).join(" ")}
          fill="currentColor"
          fillOpacity={0.15}
          stroke="currentColor"
          strokeWidth={1.5}
          vectorEffect="non-scaling-stroke"
        />
      ))}
    </svg>
  );
}
