"use client";

import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";

import {
  ANALYSIS_MODE_COPY,
  clampToPolygon,
  confidenceTone,
  formatCategory,
  formatRoomType,
  wizardApi,
  type ObjectOverride,
  type ReviewEdits,
  type ReviewObject,
  type ReviewPayload,
  type ReviewRoom,
  type ValidationReport,
} from "@/lib/wizard";
import {
  INITIAL_STATE,
  countChanges,
  editorReducer,
  idsInRoom,
  isDirty,
  newObjectSpec,
  offsetForPaste,
  resolveObjects,
  toClipboard,
  toEdits,
  type EditorDoc,
  type LightOverride,
  type ResolvedObject,
  type RoomFinishEdit,
} from "@/lib/editor";
import {
  DEFAULT_SNAP,
  align,
  distribute,
  rotationToNearestWall,
  type AlignMode,
  type SnapSettings,
} from "@/lib/snapping";
import { floorGroups } from "@/lib/floors";
import { NAMED_PRESETS } from "@/lib/viewer/lighting";
import { Alert, Button, Select } from "@/components/ui";
import { clearDraft, loadDraft, saveDraft } from "@/lib/reviewDraft";
import { EditorToolbar } from "./EditorToolbar";
import { ALL_FLOORS, FloorPicker } from "./FloorPicker";
import { FloorsPanel } from "./FloorsPanel";
import { Inspector } from "./Inspector";
import { PlanMap } from "./PlanMap";
import { RoomEditor } from "./RoomEditor";
import { CheckIcon, ChevronIcon, InfoIcon, TrashIcon, UndoIcon, WarningIcon } from "./icons";

/** Arrow-key nudge, in metres; Alt gives the finer step. */
const NUDGE = 0.05;
const NUDGE_FINE = 0.01;

export interface ReviewStepProps {
  projectId: string;
  review: ReviewPayload;
  busy: boolean;
  /** Lighting the project was last built with; the choice starts from it. */
  initialLighting?: string;
  /** Why a model cannot be built on this computer, if it cannot. */
  buildProblem?: string | null;
  /** Resolves to the re-check of the edited scene, or `null` if not applied. */
  onApply: (edits: ReviewEdits) => Promise<ValidationReport | null>;
  /** Re-reads the drawing with the plans stacked this way, bottom floor first. */
  onStoreys: (stacks: string[][]) => void;
  /** `lighting` is a preset id for the build, or "auto"; see modules/lighting_config.py. */
  onGenerate: (options: { lighting: string; video: boolean }) => void;
}

/**
 * Step 3 — what the AI understood, before any render time is spent.
 *
 * The point of this screen is *disagreement*: everything shown is editable or
 * removable, and the things the pipeline threw away are shown too, so the user
 * can tell the difference between "not in the room" and "not detected".
 *
 * All pending edits live in one document (see `lib/editor`), which is what
 * makes undo able to restore a whole batch operation rather than one field.
 */
export function ReviewStep({
  projectId,
  review,
  busy,
  initialLighting,
  buildProblem,
  onApply,
  onStoreys,
  onGenerate,
}: ReviewStepProps) {
  const [state, dispatch] = useReducer(editorReducer, INITIAL_STATE);
  const [snap, setSnap] = useState<SnapSettings>(DEFAULT_SNAP);
  const [selectedRoom, setSelectedRoom] = useState<string | null>(null);
  const [hovered, setHovered] = useState<string | null>(null);
  const [showIgnored, setShowIgnored] = useState(false);
  const [validation, setValidation] = useState<ValidationReport | null>(null);
  const [checking, setChecking] = useState(false);
  const [checkProblem, setCheckProblem] = useState<string | null>(null);
  const [lighting, setLighting] = useState(() =>
    NAMED_PRESETS.some((preset) => preset.id === initialLighting) ? initialLighting! : "auto",
  );
  // Off by default: the video renders every frame in Blender and turns a
  // build of seconds into one of minutes.
  const [video, setVideo] = useState(false);

  // One floor at a time from two floors up: a sheet of ten plans shown whole is
  // ten postage stamps, and a list of four hundred rooms is not a list.
  const floors = useMemo(() => floorGroups(review.levels), [review.levels]);
  const [floor, setFloor] = useState<string>(() =>
    floors.length > 1 ? (floors.find((g) => g.index === 0) ?? floors[0]).id : ALL_FLOORS,
  );
  const floorRooms = useMemo(() => {
    const shown = floors.find((g) => g.id === floor);
    if (!shown) return review.rooms;
    const ids = new Set(shown.rooms);
    return review.rooms.filter((room) => ids.has(room.id));
  }, [floors, floor, review.rooms]);
  const showFloor = (id: string) => {
    setFloor(id);
    // Delete and the arrow keys act on the selection, which would be out of sight.
    setSelectedRoom(null);
    dispatch({ type: "clear-selection" });
  };

  const { doc, selection, clipboard, past, future } = state;
  const dirty = isDirty(doc);

  // ---- Unapplied edits survive leaving ------------------------------------
  //
  // They exist only here until Apply. Kept in this browser as they are made,
  // so closing the app or opening another project does not discard them.
  const [restored, setRestored] = useState(false);
  const draftReady = useRef(false);
  useEffect(() => {
    const draft = loadDraft(projectId, review);
    if (draft) {
      dispatch({ type: "load", doc: draft });
      setRestored(true);
    }
    draftReady.current = true;
    // Once per project; a new review after Apply has nothing to restore.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);
  useEffect(() => {
    if (!draftReady.current) return;
    if (dirty) saveDraft(projectId, review, doc);
    else clearDraft(projectId);
  }, [projectId, review, doc, dirty]);

  const resolved = useMemo(() => resolveObjects(review, doc), [review, doc]);
  const floorResolved = useMemo(() => {
    if (floorRooms === review.rooms) return resolved;
    const ids = new Set(floorRooms.map((room) => room.id));
    return new Map([...resolved].filter(([, entry]) => ids.has(entry.object.room_id)));
  }, [resolved, floorRooms, review.rooms]);

  const selectedObjects = useMemo(
    () =>
      selection
        .map((id) => resolved.get(id)?.object)
        .filter((object): object is ReviewObject => Boolean(object)),
    [selection, resolved],
  );

  // A piece on a plan built nine times is nine pieces.
  const timesBuilt = useMemo(
    () => new Map(floors.flatMap((g) => g.rooms.map((id) => [id, g.levels.length] as const))),
    [floors],
  );
  const buildCount = useMemo(() => {
    let count = 0;
    for (const entry of resolved.values()) {
      if (entry.removed) continue;
      if (entry.object.will_build || doc.kept.includes(entry.object.id) || entry.edited) {
        count += timesBuilt.get(entry.object.room_id) ?? 1;
      }
    }
    return count;
  }, [resolved, doc.kept, timesBuilt]);

  // -------------------------------------------------------------------------
  // Commands
  // -------------------------------------------------------------------------

  const patchSelection = useCallback(
    (patch: ObjectOverride) => dispatch({ type: "patch", ids: selection, patch }),
    [selection],
  );

  const duplicate = useCallback(() => {
    const specs = offsetForPaste(toClipboard(selection, resolved), review);
    if (specs.length) dispatch({ type: "add", specs });
  }, [selection, resolved, review]);

  const paste = useCallback(() => {
    if (clipboard.length) {
      dispatch({ type: "add", specs: offsetForPaste(clipboard, review) });
    }
  }, [clipboard, review]);

  const applyAlign = useCallback(
    (mode: AlignMode) => {
      const positions = align(selectedObjects, mode);
      for (const [id, position] of Object.entries(positions)) {
        const room = resolved.get(id)?.room;
        dispatch({
          type: "patch",
          ids: [id],
          patch: { position: room ? clampToPolygon(position, room.polygon) : position },
        });
      }
    },
    [selectedObjects, resolved],
  );

  const applyDistribute = useCallback(
    (axis: "x" | "y") => {
      const positions = distribute(selectedObjects, axis);
      for (const [id, position] of Object.entries(positions)) {
        dispatch({ type: "patch", ids: [id], patch: { position } });
      }
    },
    [selectedObjects],
  );

  const rotateToWall = useCallback(() => {
    for (const object of selectedObjects) {
      const room = resolved.get(object.id)?.room;
      if (!room) continue;
      const angle = rotationToNearestWall(object, room);
      if (angle !== null) {
        dispatch({ type: "patch", ids: [object.id], patch: { rotation_z: angle } });
      }
    }
  }, [selectedObjects, resolved]);

  const selectAll = useCallback(() => {
    const ids = selectedRoom
      ? idsInRoom(review, selectedRoom)
      : [...floorResolved.keys()];
    dispatch({ type: "select", ids, mode: "replace" });
  }, [selectedRoom, review, floorResolved]);

  // -------------------------------------------------------------------------
  // Keyboard
  // -------------------------------------------------------------------------

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (target && /^(INPUT|SELECT|TEXTAREA)$/.test(target.tagName)) return;

      const meta = event.ctrlKey || event.metaKey;

      if (meta && event.key.toLowerCase() === "z") {
        event.preventDefault();
        dispatch({ type: event.shiftKey ? "redo" : "undo" });
        return;
      }
      if (meta && event.key.toLowerCase() === "y") {
        event.preventDefault();
        dispatch({ type: "redo" });
        return;
      }
      if (meta && event.key.toLowerCase() === "a") {
        event.preventDefault();
        selectAll();
        return;
      }
      if (meta && event.key.toLowerCase() === "c") {
        if (selection.length) {
          event.preventDefault();
          dispatch({ type: "copy", specs: toClipboard(selection, resolved) });
        }
        return;
      }
      if (meta && event.key.toLowerCase() === "v") {
        event.preventDefault();
        paste();
        return;
      }
      if (meta && event.key.toLowerCase() === "d") {
        event.preventDefault();
        duplicate();
        return;
      }
      if (event.key === "Escape") {
        dispatch({ type: "clear-selection" });
        return;
      }
      if ((event.key === "Delete" || event.key === "Backspace") && selection.length) {
        event.preventDefault();
        dispatch({ type: "remove", ids: selection });
        dispatch({ type: "clear-selection" });
        return;
      }

      // Arrow keys nudge. Dragging is quick but imprecise; this is how a user
      // moves a sofa exactly 20 cm without fighting the pointer.
      const deltas: Record<string, [number, number]> = {
        ArrowLeft: [-1, 0],
        ArrowRight: [1, 0],
        ArrowUp: [0, 1],
        ArrowDown: [0, -1],
      };
      const delta = deltas[event.key];
      if (!delta || !selection.length) return;

      event.preventDefault();
      const step = event.altKey ? NUDGE_FINE : NUDGE;
      for (const id of selection) {
        const entry = resolved.get(id);
        if (!entry || entry.object.locked || entry.removed) continue;
        const next = {
          x: entry.object.position.x + delta[0] * step,
          y: entry.object.position.y + delta[1] * step,
        };
        dispatch({
          type: "patch",
          ids: [id],
          patch: {
            position:
              entry.object.support === "floor"
                ? clampToPolygon(next, entry.room.polygon)
                : next,
          },
        });
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selection, resolved, selectAll, paste, duplicate]);

  // -------------------------------------------------------------------------
  // Apply and validate
  // -------------------------------------------------------------------------

  const handleApply = async () => {
    const report = await onApply(toEdits(doc));
    // Not applied: the edits stay, with their undo history, to try again.
    if (!report) return;
    dispatch({ type: "reset" });
    setRestored(false);
    setValidation(report);
    setCheckProblem(null);
  };

  const runCheck = async () => {
    setChecking(true);
    setCheckProblem(null);
    try {
      setValidation(await wizardApi.validate(projectId));
    } catch (exc) {
      setCheckProblem(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setChecking(false);
    }
  };

  const visibleRooms = selectedRoom
    ? floorRooms.filter((room) => room.id === selectedRoom)
    : floorRooms;

  return (
    <div className="space-y-6">
      {restored && dirty && (
        <Alert
          tone="info"
          title="Your unapplied changes are still here"
          onDismiss={() => setRestored(false)}
        >
          <p>
            You left this project with {countChanges(doc)} change
            {countChanges(doc) === 1 ? "" : "s"} not applied.
          </p>
          <Button
            variant="ghost"
            size="sm"
            className="mt-2"
            onClick={() => {
              dispatch({ type: "reset" });
              setRestored(false);
            }}
          >
            Discard them
          </Button>
        </Alert>
      )}

      {/* ---- How this was analysed ------------------------------------ */}
      {review.analysis && (
        <section
          aria-label="How this was analysed"
          className="flex flex-wrap gap-x-5 gap-y-1 rounded-xl border border-line bg-surface px-4 py-3 text-[13px] text-secondary"
        >
          <span>Engine: <span className="text-primary">{review.analysis.engine}</span></span>
          <span>AI: <span className="text-primary">{review.analysis.ai}</span></span>
          <span>Network: <span className="text-primary">{review.analysis.network}</span></span>
          <span>
            Reference images:{" "}
            <span className="text-primary">
              {review.analysis.reference_images > 0 ? review.analysis.reference_images : "none (optional)"}
            </span>
          </span>
        </section>
      )}

      {review.floors && <FloorsPanel floors={review.floors} busy={busy} onApply={onStoreys} />}

      {/* ---- Summary ------------------------------------------------- */}
      <section className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat label="Rooms" value={`${review.totals.rooms_with_imagery}/${review.totals.rooms}`}
              hint="with reference imagery" />
        <Stat label="Objects" value={String(buildCount)} hint="will be built" />
        <Stat label="Lights" value={String(review.totals.lights)} hint="recovered fixtures" />
        <Stat
          label="Confidence"
          value={review.confidence.mean ? review.confidence.mean.toFixed(2) : "—"}
          hint="mean across objects"
        />
      </section>

      {/* ---- Warnings ------------------------------------------------ */}
      {review.warnings.length > 0 && (
        <section className="rounded-xl border border-warning-border bg-warning-surface p-4">
          <h3 className="flex items-center gap-2 text-sm font-semibold text-warning-text">
            <WarningIcon className="h-4 w-4" />
            Worth checking before you generate
          </h3>
          <ul className="mt-2 space-y-1">
            {review.warnings.map((warning) => (
              <li key={warning} className="text-sm leading-relaxed text-warning-text">
                • {warning}
              </li>
            ))}
          </ul>
        </section>
      )}

      <ValidationPanel
        report={validation}
        checking={checking}
        dirty={dirty}
        onRun={runCheck}
      />
      {checkProblem && (
        <Alert tone="danger" title="The checks could not run">
          {checkProblem}
        </Alert>
      )}

      {/* ---- Images and how each was used ---------------------------- */}
      {review.images.length > 0 && (
      <section>
        <h3 className="mb-3 text-sm font-semibold text-primary">
          Reference images and how each was used
        </h3>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {review.images.map((image) => {
            const copy = ANALYSIS_MODE_COPY[image.analysis_mode];
            return (
              <article
                key={image.image_id}
                className="overflow-hidden rounded-xl border border-line-subtle bg-surface"
              >
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src={wizardApi.imageUrl(projectId, image.file)}
                  alt={image.file}
                  className="h-32 w-full bg-black/40 object-cover"
                />
                <div className="space-y-1.5 p-3">
                  <p className="truncate font-mono text-[11px] text-secondary" title={image.file}>
                    {image.file}
                  </p>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Tag tone="neutral">{image.image_class.replace(/_/g, " ")}</Tag>
                    <Tag tone={image.contributes_appearance ? "sky" : "amber"}>{copy.label}</Tag>
                    {image.medium === "photo" ? (
                      <Tag tone="emerald">photo</Tag>
                    ) : (
                      <Tag tone="neutral">{image.medium}</Tag>
                    )}
                  </div>
                  <p className="text-[11px] leading-relaxed text-tertiary">{copy.detail}</p>
                </div>
              </article>
            );
          })}
        </div>
      </section>
      )}

      {/* ---- Editor -------------------------------------------------- */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold text-primary">Detected layout</h3>
          {selectedRoom && (
            <button
              type="button"
              onClick={() => setSelectedRoom(null)}
              className="text-xs text-accent-text hover:text-accent-text"
            >
              Show all rooms
            </button>
          )}
        </div>

        {floors.length > 1 && <FloorPicker groups={floors} value={floor} onChange={showFloor} />}
        {floors.length === 1 && floors[0].levels.length > 1 && (
          <p className="text-sm text-secondary">
            {floors[0].label}. A change here is made on all of its floors.
          </p>
        )}

        <EditorToolbar
          selectionCount={selection.length}
          canUndo={past.length > 0}
          canRedo={future.length > 0}
          clipboardCount={clipboard.length}
          snap={snap}
          onSnapChange={setSnap}
          onUndo={() => dispatch({ type: "undo" })}
          onRedo={() => dispatch({ type: "redo" })}
          onCopy={() => dispatch({ type: "copy", specs: toClipboard(selection, resolved) })}
          onPaste={paste}
          onDuplicate={duplicate}
          onDelete={() => {
            dispatch({ type: "remove", ids: selection });
            dispatch({ type: "clear-selection" });
          }}
          onLock={(locked) => patchSelection({ locked })}
          onAlign={applyAlign}
          onDistribute={applyDistribute}
          onRotateToWall={rotateToWall}
          onSelectAll={selectAll}
        />

        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_20rem]">
          <PlanMap
            rooms={floorRooms}
            resolved={floorResolved}
            selection={selection}
            onSelect={(ids, mode) => dispatch({ type: "select", ids, mode })}
            onTransform={(patches) => {
              for (const [id, patch] of Object.entries(patches)) {
                dispatch({ type: "patch", ids: [id], patch });
              }
            }}
            selectedRoomId={selectedRoom}
            onSelectRoom={setSelectedRoom}
            snap={snap}
            highlightedObjectId={hovered}
          />

          {selectedObjects.length > 0 ? (
            <Inspector
              objects={selectedObjects}
              rooms={floorRooms}
              vocabulary={review.vocabulary}
              editedIds={new Set(Object.keys(doc.overrides))}
              removedIds={new Set(doc.removed)}
              onPatch={patchSelection}
              onRevert={() => dispatch({ type: "revert", ids: selection })}
              onToggleRemoved={() => {
                const anyRemoved = selection.some((id) => doc.removed.includes(id));
                dispatch({ type: anyRemoved ? "restore" : "remove", ids: selection });
              }}
              onClose={() => dispatch({ type: "clear-selection" })}
            />
          ) : (
            <aside className="hidden rounded-xl border border-dashed border-line p-6 text-center text-xs leading-relaxed text-tertiary lg:flex lg:items-center lg:justify-center">
              Select an object in the plan to move, rotate, resize, reclassify,
              swap its asset or change its material.
            </aside>
          )}
        </div>
      </section>

      {/* ---- Rooms --------------------------------------------------- */}
      <section className="space-y-3">
        <h3 className="text-sm font-semibold text-primary">Rooms and their contents</h3>
        {visibleRooms.map((room) => (
          <RoomPanel
            key={room.id}
            room={room}
            // Forty open rooms are a page nobody scrolls to the end of.
            startOpen={visibleRooms.length <= 12}
            doc={doc}
            resolved={resolved}
            vocabulary={review.vocabulary}
            roomTypeOptions={review.vocabulary.room_types}
            selection={selection}
            onSelectObject={(id, additive) =>
              dispatch({ type: "select", ids: [id], mode: additive ? "toggle" : "replace" })
            }
            onRoomType={(value) =>
              dispatch({ type: "room-type", roomId: room.id, value })
            }
            onToggleRemoved={(id) =>
              dispatch({
                type: doc.removed.includes(id) ? "restore" : "remove",
                ids: [id],
              })
            }
            onToggleKept={(id) =>
              dispatch({ type: "keep", ids: [id], keep: !doc.kept.includes(id) })
            }
            onHover={setHovered}
            onFinish={(patch) => dispatch({ type: "finish", roomId: room.id, patch })}
            onLight={(lightId, patch) => dispatch({ type: "light", lightId, patch })}
            onRemoveLight={(lightId) => dispatch({ type: "remove-light", lightId })}
            onAddLight={(kind) =>
              dispatch({ type: "add-light", spec: { kind, room_id: room.id } })
            }
            onRestoreLight={(lightId) => dispatch({ type: "restore-light", lightId })}
            onDropAddedLight={(index) => dispatch({ type: "drop-added-light", index })}
            onAddObject={(category) =>
              dispatch({ type: "add", specs: [newObjectSpec(category, room)] })
            }
          />
        ))}
      </section>

      {/* ---- Ignored detections -------------------------------------- */}
      {review.ignored.length > 0 && (
        <section className="rounded-xl border border-line-subtle bg-surface">
          <button
            type="button"
            onClick={() => setShowIgnored((value) => !value)}
            className="flex w-full items-center gap-2 px-4 py-3 text-left text-sm text-secondary hover:text-primary"
          >
            <ChevronIcon
              className={`h-3.5 w-3.5 transition-transform ${showIgnored ? "rotate-90" : ""}`}
            />
            Ignored detections
            <span className="text-tertiary">
              ({review.ignored.reduce((total, entry) => total + entry.count, 0)})
            </span>
          </button>
          {showIgnored && (
            <ul className="space-y-2 border-t border-line-subtle px-4 py-3">
              {review.ignored.map((entry) => (
                <li key={entry.reason} className="flex gap-3 text-xs">
                  <span className="w-8 shrink-0 text-right font-mono text-secondary">
                    {entry.count}
                  </span>
                  <span className="text-tertiary">{entry.explanation}</span>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {/* ---- Actions ------------------------------------------------- */}
      <section className="sticky bottom-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line bg-raised/90 p-4 backdrop-blur">
        <p className="text-xs text-secondary">
          {dirty ? (
            <>
              <span className="text-primary">{countChanges(doc)}</span> pending change
              {countChanges(doc) === 1 ? "" : "s"}
              {past.length > 0 && (
                <span className="text-tertiary"> · {past.length} undo step
                  {past.length === 1 ? "" : "s"}</span>
              )}
            </>
          ) : (
            <>
              <span className="text-primary">{buildCount}</span> objects ready to build
            </>
          )}
        </p>

        <div className="flex flex-wrap items-center gap-2.5">
          {dirty && (
            <Button
              variant="secondary"
              disabled={busy}
              onClick={handleApply}
              icon={<CheckIcon className="h-3.5 w-3.5" />}
            >
              Apply changes
            </Button>
          )}
          {/* The build's lighting: the same presets the viewer offers. It can
              still be changed in the viewer afterwards; this decides the
              .blend, the walkthrough render and what "As built" means. */}
          <label className="sr-only" htmlFor="archx-build-lighting">
            Lighting for the build
          </label>
          <select
            id="archx-build-lighting"
            value={lighting}
            disabled={busy}
            onChange={(event) => setLighting(event.target.value)}
            title="Lighting for the build"
            className="h-9 cursor-pointer rounded-lg border border-line-strong bg-transparent px-2.5 text-sm text-primary disabled:opacity-50"
          >
            <option value="auto" className="bg-raised">
              Lighting: auto
            </option>
            {NAMED_PRESETS.map((preset) => (
              <option key={preset.id} value={preset.id} className="bg-raised">
                Lighting: {preset.label}
              </option>
            ))}
          </select>
          <label
            className="flex h-9 cursor-pointer items-center gap-2 rounded-lg border border-line-strong px-2.5 text-sm text-primary"
            title="Also render a walkthrough video (MP4). Adds a few minutes to the build."
          >
            <input
              type="checkbox"
              checked={video}
              disabled={busy}
              onChange={(event) => setVideo(event.target.checked)}
              className="size-3.5 accent-[--color-accent-solid]"
            />
            Walkthrough video
          </label>
          <Button
            variant="primary"
            disabled={busy || dirty}
            title={dirty ? "Apply your changes first" : undefined}
            onClick={() => onGenerate({ lighting, video })}
          >
            Generate 3D model
          </Button>
        </div>
        {buildProblem && (
          <p className="basis-full text-xs text-warning-text" role="status">
            {buildProblem}
          </p>
        )}
      </section>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Validation panel
// ---------------------------------------------------------------------------

/**
 * Results of the deterministic re-check.
 *
 * Deliberately advisory: it never blocks generation, because reaching this
 * screen means the user has looked at the scene and chosen it. An error here
 * says "this will render badly", not "this is forbidden".
 */
function ValidationPanel({
  report,
  checking,
  dirty,
  onRun,
}: {
  report: ValidationReport | null;
  checking: boolean;
  dirty: boolean;
  onRun: () => void;
}) {
  const [expanded, setExpanded] = useState(false);

  return (
    <section className="rounded-xl border border-line-subtle bg-surface p-4">
      <div className="flex flex-wrap items-center gap-3">
        <h3 className="text-sm font-semibold text-primary">Physical checks</h3>

        {report && (
          <span className="flex items-center gap-2 text-xs">
            <Tag tone={report.errors > 0 ? "amber" : "emerald"}>
              {report.errors} error{report.errors === 1 ? "" : "s"}
            </Tag>
            <Tag tone="neutral">
              {report.warnings} warning{report.warnings === 1 ? "" : "s"}
            </Tag>
          </span>
        )}

        <button
          type="button"
          onClick={onRun}
          disabled={checking}
          className="ml-auto rounded-lg border border-line px-3 py-1.5 text-xs text-secondary transition-colors hover:border-line-strong hover:text-primary disabled:opacity-40"
        >
          {checking ? "Checking…" : report ? "Re-check" : "Run checks"}
        </button>
      </div>

      <p className="mt-2 text-[11px] leading-relaxed text-tertiary">
        Collision, containment, support, door clearance, circulation and
        reachability — all geometric, no AI. Findings are advisory: your
        placements are never overruled.
        {dirty && " Apply your pending changes to check them."}
      </p>

      {report && report.issues.length > 0 && (
        <>
          <button
            type="button"
            onClick={() => setExpanded((value) => !value)}
            className="mt-3 flex items-center gap-2 text-xs text-accent-text hover:text-accent-text"
          >
            <ChevronIcon
              className={`h-3 w-3 transition-transform ${expanded ? "rotate-90" : ""}`}
            />
            {expanded ? "Hide" : "Show"} {report.issues.length} finding
            {report.issues.length === 1 ? "" : "s"}
          </button>

          {expanded && (
            <ul className="mt-2 max-h-72 space-y-1.5 overflow-y-auto">
              {report.issues.map((issue, index) => (
                <li
                  key={`${issue.kind}-${issue.subject}-${index}`}
                  className="flex gap-2.5 rounded-lg border border-line-subtle px-2.5 py-2 text-[11px]"
                >
                  <span
                    className={`mt-1 h-1.5 w-1.5 shrink-0 rounded-full ${
                      issue.severity === "error" ? "bg-danger-solid" : "bg-warning-solid"
                    }`}
                  />
                  <span className="min-w-0 flex-1">
                    <span className="font-mono text-secondary">{issue.kind}</span>
                    <span className="text-tertiary"> — {issue.detail}</span>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}

// ---------------------------------------------------------------------------
// Room panel
// ---------------------------------------------------------------------------

function RoomPanel({
  room,
  startOpen,
  doc,
  resolved,
  vocabulary,
  roomTypeOptions,
  selection,
  onSelectObject,
  onRoomType,
  onToggleRemoved,
  onToggleKept,
  onHover,
  onFinish,
  onLight,
  onRemoveLight,
  onRestoreLight,
  onDropAddedLight,
  onAddLight,
  onAddObject,
}: {
  room: ReviewRoom;
  startOpen: boolean;
  doc: EditorDoc;
  resolved: Map<string, ResolvedObject>;
  vocabulary: ReviewPayload["vocabulary"];
  roomTypeOptions: string[];
  selection: string[];
  onSelectObject: (id: string, additive: boolean) => void;
  onRoomType: (value: string) => void;
  onToggleRemoved: (id: string) => void;
  onToggleKept: (id: string) => void;
  onHover: (id: string | null) => void;
  onFinish: (patch: RoomFinishEdit) => void;
  onLight: (lightId: string, patch: LightOverride) => void;
  onRemoveLight: (lightId: string) => void;
  onRestoreLight: (lightId: string) => void;
  onDropAddedLight: (index: number) => void;
  onAddLight: (kind: string) => void;
  onAddObject: (category: string) => void;
}) {
  const [open, setOpen] = useState(startOpen && room.object_count > 0);
  const currentType = doc.roomTypes[room.id] ?? room.room_type;
  const selected = new Set(selection);
  // What the room holds as edited: its own objects, less any moved away, plus
  // those moved or added here and not applied yet.
  const objects = [...resolved.values()].filter(
    (entry) => entry.object.room_id === room.id,
  );

  return (
    <article className="overflow-hidden rounded-xl border border-line-subtle bg-surface">
      <header className="flex flex-wrap items-center gap-3 border-b border-line-subtle px-4 py-3">
        <button
          type="button"
          onClick={() => setOpen((value) => !value)}
          className="flex items-center gap-2 text-sm font-medium text-primary"
        >
          <ChevronIcon
            className={`h-3.5 w-3.5 text-tertiary transition-transform ${open ? "rotate-90" : ""}`}
          />
          {formatRoomType(currentType)}
        </button>

        <span className="font-mono text-[11px] text-tertiary">
          {room.area.toFixed(1)} m² · {room.width.toFixed(1)}×{room.depth.toFixed(1)} m
        </span>

        {objects.length === 0 && <Tag tone="amber">nothing to build — will be empty</Tag>}

        <div className="ml-auto flex items-center gap-2">
          <label className="text-[11px] text-tertiary">
            Room type
            <select
              value={currentType}
              onChange={(event) => onRoomType(event.target.value)}
              className="ml-2 rounded-md border border-line bg-raised px-2 py-1 text-xs text-primary focus-visible:ring-1 focus-visible:ring-focus focus-visible:outline-none"
            >
              {roomTypeOptions.map((value) => (
                <option key={value} value={value}>
                  {formatRoomType(value)}
                </option>
              ))}
            </select>
          </label>
        </div>
      </header>

      {open && (
        <>
          <div className="divide-y divide-line-subtle">
            {objects.length === 0 ? (
              <p className="px-4 py-6 text-center text-xs text-tertiary">
                This room has no furniture. Set its room type if it is wrong, or
                add objects below.
              </p>
            ) : (
              objects.map((entry) => {
                const id = entry.object.id;
                return (
                  <ObjectRow
                    key={id}
                    object={entry.object}
                    edited={entry.edited}
                    pending={Boolean(entry.pending)}
                    selected={selected.has(id)}
                    removed={entry.removed}
                    kept={doc.kept.includes(id)}
                    onSelect={(additive) => onSelectObject(id, additive)}
                    onToggleRemoved={() => onToggleRemoved(id)}
                    onToggleKept={() => onToggleKept(id)}
                    onHover={onHover}
                  />
                );
              })
            )}
            <div className="px-4 py-2.5">
              <Select
                aria-label={`Add an object to ${formatRoomType(currentType)}`}
                value=""
                onChange={(event) => {
                  if (event.target.value) onAddObject(event.target.value);
                }}
                className="max-w-56 text-xs"
              >
                <option value="">Add an object…</option>
                {vocabulary.categories.map(({ category }) => (
                  <option key={category} value={category}>
                    {formatCategory(category)}
                  </option>
                ))}
              </Select>
            </div>
          </div>

          <RoomEditor
            room={room}
            vocabulary={vocabulary}
            finishEdit={doc.finishes[room.id]}
            lightEdits={doc.lights}
            removedLights={new Set(doc.removedLights)}
            addedLights={doc.addedLights
              .map((spec, index) => ({ index, kind: spec.kind, roomId: spec.room_id }))
              .filter((entry) => entry.roomId === room.id)}
            onFinish={onFinish}
            onLight={onLight}
            onRemoveLight={onRemoveLight}
            onRestoreLight={onRestoreLight}
            onDropAddedLight={onDropAddedLight}
            onAddLight={onAddLight}
          />
        </>
      )}
    </article>
  );
}

function ObjectRow({
  object,
  edited,
  pending,
  selected,
  removed,
  kept,
  onSelect,
  onToggleRemoved,
  onToggleKept,
  onHover,
}: {
  object: ReviewObject;
  edited: boolean;
  /** Added here and not applied yet. */
  pending: boolean;
  selected: boolean;
  removed: boolean;
  kept: boolean;
  onSelect: (additive: boolean) => void;
  onToggleRemoved: () => void;
  onToggleKept: () => void;
  onHover: (id: string | null) => void;
}) {
  // "sofa (generated)" beside "sofa" says nothing; a label from a photograph or
  // from the user does.
  const note =
    object.label && object.label !== `${formatCategory(object.category)} (generated)`
      ? object.label
      : "";
  const tone = confidenceTone(object.confidence);
  const willBuild = !removed && (object.will_build || kept || edited);

  return (
    <div
      onMouseEnter={() => onHover(object.id)}
      onMouseLeave={() => onHover(null)}
      onClick={(event) => onSelect(event.shiftKey)}
      className={`flex cursor-pointer flex-wrap items-center gap-3 px-4 py-2.5 transition-colors hover:bg-surface ${
        removed ? "opacity-45" : ""
      } ${selected ? "bg-accent-surface ring-1 ring-inset ring-focus" : ""}`}
    >
      <span
        className={`h-1.5 w-1.5 shrink-0 rounded-full ${
          tone === "high" ? "bg-success-solid" : tone === "medium" ? "bg-warning-solid" : "bg-danger-solid"
        }`}
      />

      <button
        type="button"
        aria-pressed={selected}
        className={`min-w-0 flex-1 truncate rounded-xs text-left text-sm focus-visible:ring-1 focus-visible:ring-focus focus-visible:outline-none ${
          removed ? "text-tertiary line-through" : "text-primary"
        }`}
        title={object.label || object.category}
      >
        {formatCategory(object.category)}
        {note && <span className="ml-2 text-xs text-tertiary">{note}</span>}
      </button>

      <span className="hidden font-mono text-[11px] text-tertiary sm:block">
        {object.dimensions.width.toFixed(2)}×{object.dimensions.depth.toFixed(2)}×
        {object.dimensions.height.toFixed(2)} m
      </span>

      {object.observation_count > 1 && (
        <Tag tone="emerald">{object.observation_count} views</Tag>
      )}

      {object.uncertain && !kept && !edited && <Tag tone="amber">uncertain — skipped</Tag>}
      {kept && <Tag tone="sky">kept</Tag>}
      {edited && <Tag tone="sky">edited</Tag>}
      {pending && <Tag tone="sky">new</Tag>}
      {object.locked && <Tag tone="neutral">locked</Tag>}

      <span className="w-10 text-right font-mono text-[11px] text-secondary">
        {object.confidence.toFixed(2)}
      </span>

      {/* The row itself selects, so the buttons must not bubble into it. */}
      <div className="flex gap-1" onClick={(event) => event.stopPropagation()}>
        {object.uncertain && !removed && (
          <button
            type="button"
            onClick={onToggleKept}
            title={kept ? "Skip this detection again" : "Build this despite low confidence"}
            className="rounded-md p-1.5 text-tertiary transition-colors hover:bg-surface-hover hover:text-accent-text"
          >
            <CheckIcon className="h-3.5 w-3.5" />
          </button>
        )}
        <button
          type="button"
          onClick={onToggleRemoved}
          title={removed ? "Restore this object" : "Remove this object"}
          className="rounded-md p-1.5 text-tertiary transition-colors hover:bg-surface-hover hover:text-danger-text"
        >
          {removed ? <UndoIcon className="h-3.5 w-3.5" /> : <TrashIcon className="h-3.5 w-3.5" />}
        </button>
      </div>

      {!willBuild && !removed && !object.uncertain && (
        <span className="w-full text-[11px] text-warning-text">
          <InfoIcon className="mr-1 inline h-3 w-3" />
          withheld by validation
        </span>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Small pieces
// ---------------------------------------------------------------------------

function Stat({ label, value, hint }: { label: string; value: string; hint: string }) {
  return (
    <div className="rounded-xl border border-line-subtle bg-surface px-4 py-3">
      <p className="font-mono text-[10px] tracking-widest text-tertiary uppercase">{label}</p>
      <p className="mt-1 text-xl font-semibold text-primary">{value}</p>
      <p className="mt-0.5 text-[11px] text-tertiary">{hint}</p>
    </div>
  );
}

function Tag({
  children,
  tone = "neutral",
}: {
  children: React.ReactNode;
  tone?: "neutral" | "sky" | "amber" | "emerald";
}) {
  const tones = {
    neutral: "border-line text-secondary",
    sky: "border-accent-border text-accent-text",
    amber: "border-warning-border text-warning-text",
    emerald: "border-success-border text-success-text",
  } as const;

  return (
    <span
      className={`rounded-full border px-2 py-0.5 text-[10px] whitespace-nowrap ${tones[tone]}`}
    >
      {children}
    </span>
  );
}
