"use client";

/**
 * ArchX3D — Interactive architectural viewer
 * ==========================================
 * The top-level component: owns the canvas, the DOM overlays, keyboard
 * shortcuts, fullscreen and screenshots, and joins them to the scene through a
 * single imperative command handle.
 *
 * The DOM / scene boundary
 * ------------------------
 * Everything in this file is DOM. Everything inside `<Canvas>` is three.js, and
 * lives in `Scene.tsx`. The two communicate in exactly two ways:
 *
 * * **Down** — props on `<Scene>`, which are plain data.
 * * **Up** — `commandsRef`, populated from inside the canvas by
 *   `CameraController`, and a handful of callbacks reporting state the overlays
 *   need to draw.
 *
 * Keeping that boundary at a file boundary is what stops a `<div>` being
 * written into the scene graph, which fails as a blank canvas with no error.
 *
 * Re-render discipline
 * --------------------
 * `<Scene>` receives `settings` — an object that only changes identity when a
 * setting really changes — plus stable callbacks. The frame loop never causes a
 * React render: FPS is sampled at 2 Hz, the minimap pose at 15 Hz and only when
 * the camera has actually moved, and everything else reads the settings store
 * imperatively. Walking around a building costs zero renders.
 */

import { Canvas } from "@react-three/fiber";
import Link from "next/link";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";

import type { ViewerCommands } from "./CameraController";
import { LightingPanel } from "./LightingPanel";
import type { FileSun } from "./LightRig";
import { LoadingOverlay } from "./LoadingOverlay";
import { Minimap } from "./Minimap";
import type { Aim } from "./OpeningManager";
import { OpeningsPanel } from "./OpeningsPanel";
import { RoomNavigator } from "./RoomNavigator";
import { LAMP_BUDGET, LAMP_BUDGET_REDUCED, RendererSettings, Scene } from "./Scene";
import { SettingsPanel } from "./SettingsPanel";
import { Toolbar } from "./Toolbar";
import { CubeIcon, DownloadIcon, WalkIcon } from "./icons";
import { cn } from "@/components/ui";
import { useGLTFModel } from "@/hooks/useGLTFModel";
import { detectionQuality, type ModelIndex } from "@/hooks/useRoofDetection";
import { useViewerSettings } from "@/hooks/useViewerSettings";
import { datumOf } from "@/lib/viewer/bounds";
import { floorPlace, type Floor, type FloorView } from "@/lib/viewer/floors";
import { modelSettings } from "@/lib/viewer/lighting";
import { openingName, type Opening } from "@/lib/viewer/openings";
import { planQuality } from "@/lib/viewer/quality";
import type { RoomInfo, ViewerSource, ViewMode } from "@/types/viewer";
import { VIEW_MODES } from "@/types/viewer";

const IS_DEVELOPMENT = process.env.NODE_ENV !== "production";

/**
 * Keys the walk controller consumes.
 *
 * While the pointer is locked these are movement, not shortcuts — so `W` walks
 * forward rather than switching to walk mode, and `S` steps back rather than
 * opening settings. Suppressing the shortcut is the only correct resolution:
 * the alternative is a viewer where walking backwards opens a panel.
 */
const MOVEMENT_CODES = new Set([
  "KeyW", "KeyA", "KeyS", "KeyD", "KeyQ", "KeyE", "Space",
  "ShiftLeft", "ShiftRight",
]);

const NO_ROOMS: readonly RoomInfo[] = [];
const NO_FLOORS: readonly Floor[] = [];

export interface ViewerProps {
  readonly source: ViewerSource;
  /** Rendered in the header — usually a link back to where the user came from. */
  readonly backHref?: string;
  readonly backLabel?: string;
  /**
   * Fill the parent instead of the viewport.
   *
   * The viewer is normally the whole page, so `h-screen` is right. Embedded —
   * in the comparison view, two side by side — it must take its height from
   * its container, and `h-screen` would make each side a full viewport tall.
   * The parent is responsible for being positioned and having a height.
   */
  readonly fill?: boolean;
}

export function Viewer({
  source,
  backHref = "/",
  backLabel = "Back",
  fill = false,
}: ViewerProps) {
  const { settings, update } = useViewerSettings();
  const { model, state, retry } = useGLTFModel(source.url);

  const containerRef = useRef<HTMLDivElement>(null);
  const commandsRef = useRef<ViewerCommands | null>(null);

  const [index, setIndex] = useState<ModelIndex | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [roomsOpen, setRoomsOpen] = useState(false);
  const [openingsOpen, setOpeningsOpen] = useState(false);
  const [lightingOpen, setLightingOpen] = useState(false);
  const [aim, setAim] = useState<Aim | null>(null);
  /** Says what a door just did, for those who cannot see it move. */
  const [announcement, setAnnouncement] = useState("");
  const [lightInventory, setLightInventory] = useState<{
    lamps: number;
    sun: FileSun | null;
  } | null>(null);
  const [selectedRoom, setSelectedRoom] = useState<string | null>(null);
  const [occupiedRoom, setOccupiedRoom] = useState<string | null>(null);
  /** The floor the lists are about, and the floors that are drawn. */
  const [floor, setFloor] = useState(0);
  const [floorView, setFloorView] = useState<FloorView>(null);
  const [pointerLocked, setPointerLocked] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [fps, setFps] = useState(0);
  const [pose, setPose] = useState<{
    position: readonly [number, number];
    heading: number;
  } | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const rooms = model?.manifest.rooms ?? NO_ROOMS;
  const floors = index?.floors.list ?? NO_FLOORS;
  const ready = state.phase === "ready" && model !== null;
  const hasRoof = (index?.roofs.length ?? 0) > 0;
  const openings = index?.openings ?? null;
  const base = datumOf(index?.bounds ?? null, rooms);
  const quality = useMemo(() => detectionQuality(index), [index]);

  // What the GPU is actually asked to do, from the model's object count.
  const renderQuality = useMemo(
    () =>
      planQuality({
        meshes: index?.stats.draws ?? null,
        shadows: settings.shadows,
        autoQuality: settings.autoQuality,
      }),
    [index?.stats.draws, settings.shadows, settings.autoQuality],
  );

  // -- "As built" lighting ---------------------------------------------------
  //
  // While the preset is "model", the lighting follows whichever model is open:
  // the manifest's own lighting, or for an older file its sun. Applied once the
  // rig has reported the file's lights, and again whenever the model changes
  // (LightRig reports afresh for every scene it is given).
  // `update` is a no-op when nothing differs, so this cannot loop.
  const builtLighting = model?.manifest.lighting ?? null;
  const fileSun = lightInventory?.sun ?? null;
  useEffect(() => {
    if (!ready || !lightInventory || settings.lightingPreset !== "model") return;
    update(modelSettings(builtLighting, fileSun));
  }, [ready, lightInventory, builtLighting, fileSun, settings.lightingPreset, update]);

  // -- Floors ------------------------------------------------------------
  //
  // Opens on the ground floor, which is not the lowest one of a building with
  // a basement. The lists follow whoever is walking.
  useEffect(() => {
    const ground = floors.findIndex((f) => f.elevation > -0.75);
    setFloor(Math.max(0, ground));
    setFloorView(null);
  }, [floors]);

  useEffect(() => {
    if (settings.cameraMode !== "walk" || !occupiedRoom) return;
    const on = floors.find((f) => f.rooms.some((room) => room.id === occupiedRoom));
    if (on) setFloor(on.index);
  }, [floors, occupiedRoom, settings.cameraMode]);

  /** Show some floors, from outside: on foot the one above is up the stairs. */
  const handleFloorView = useCallback(
    (view: FloorView) => {
      setFloorView(view);
      // A room picked out on the floor just left would stay lit out of sight.
      setSelectedRoom(null);
      const place = view && floorPlace(floors[view.floor]);
      if (!place) return;
      commandsRef.current?.visit(place, "orbit");
      update({ cameraMode: "orbit" });
    },
    [floors, update],
  );

  const handleFloor = useCallback(
    (next: number) => {
      setFloor(next);
      if (floorView && settings.cameraMode === "orbit") handleFloorView({ ...floorView, floor: next });
      else setSelectedRoom(null);
    },
    [floorView, handleFloorView, settings.cameraMode],
  );

  const handleStand = useCallback(() => {
    const room = floors[floor]?.rooms[0];
    if (!room) return;
    commandsRef.current?.visit(room, "walk");
    update({ cameraMode: "walk" });
  }, [floors, floor, update]);

  // -- Toast -------------------------------------------------------------
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(null), 2600);
    return () => clearTimeout(timer);
  }, [toast]);

  // Say so when the model was too heavy to draw at full settings. Silently
  // rendering a worse image than the user configured is how a viewer gets
  // blamed for looking bad; the toast names the cause and the fix.
  const reducedReason = renderQuality.reducedReason;
  useEffect(() => {
    if (reducedReason) setToast(reducedReason);
  }, [reducedReason]);

  // -- Fullscreen --------------------------------------------------------
  useEffect(() => {
    const handle = () => setIsFullscreen(document.fullscreenElement !== null);
    document.addEventListener("fullscreenchange", handle);
    return () => document.removeEventListener("fullscreenchange", handle);
  }, []);

  const toggleFullscreen = useCallback(() => {
    if (document.fullscreenElement) {
      void document.exitFullscreen();
    } else {
      // Fullscreen the container, not the canvas: the overlays have to come
      // with it, or the user loses every control the moment they go fullscreen.
      void containerRef.current?.requestFullscreen().catch(() => {
        setToast("Fullscreen was blocked by the browser");
      });
    }
  }, []);

  // -- Actions -----------------------------------------------------------
  const handleFit = useCallback(() => {
    commandsRef.current?.resetCamera();
    setSelectedRoom(null);
  }, []);

  const handleScreenshot = useCallback(() => {
    const dataUrl = commandsRef.current?.screenshot();
    if (!dataUrl) {
      setToast("Screenshot failed");
      return;
    }

    const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
    const link = document.createElement("a");
    link.href = dataUrl;
    link.download = `archx3d-${source.label.replace(/\W+/g, "-").toLowerCase()}-${stamp}.png`;
    link.click();
    setToast("Screenshot saved");
  }, [source.label]);

  const handleSelectRoom = useCallback((room: RoomInfo) => {
    setSelectedRoom(room.id);
    commandsRef.current?.flyToRoom(room);
  }, []);

  const handleToggled = useCallback(
    (opening: Opening) => {
      const { type, place } = openingName(opening, model?.manifest.rooms ?? [], base);
      setAnnouncement(`${type}${place ? `, ${place}` : ""}: ${opening.open ? "open" : "closed"}`);
    },
    [model, base],
  );

  const handleClearRoom = useCallback(() => setSelectedRoom(null), []);

  const requestLock = useCallback(() => {
    commandsRef.current?.requestPointerLock();
  }, []);

  const openOpenings = useCallback(() => {
    setOpeningsOpen((open) => {
      if (!open) {
        setRoomsOpen(false);
        setSettingsOpen(false);
        setLightingOpen(false);
      }
      return !open;
    });
  }, []);

  // -- Keyboard ----------------------------------------------------------
  useEffect(() => {
    const handle = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      // Side by side, both viewers hear every key: only the one being used,
      // meaning the one under the pointer, answers.
      if (fill && !pointerLocked && !containerRef.current?.matches(":hover")) return;

      // Never steal a key from a form control.
      const target = event.target as HTMLElement | null;
      if (
        target &&
        (target.isContentEditable ||
          ["INPUT", "SELECT", "TEXTAREA"].includes(target.tagName))
      ) {
        return;
      }
      // A focused button only owns the keys that press it. Treating a button
      // like a text field meant that after clicking anything in the toolbar —
      // which leaves focus on that button — every shortcut was dead until the
      // user clicked the canvas: press "Orbit", then L, and nothing happened.
      if (target?.tagName === "BUTTON" && (event.code === "Enter" || event.code === "Space")) {
        return;
      }

      // While walking, movement keys are movement. See MOVEMENT_CODES.
      if (pointerLocked && MOVEMENT_CODES.has(event.code)) return;

      switch (event.code) {
        case "KeyO":
          update({ cameraMode: "orbit" });
          break;
        case "KeyW":
          update({ cameraMode: "walk" });
          break;
        case "KeyR":
          if (hasRoof) update({ showRoof: !settings.showRoof });
          break;
        case "KeyH":
          handleFit();
          break;
        case "KeyP":
          handleScreenshot();
          break;
        case "KeyF":
          update({
            viewMode: settings.viewMode === "wireframe" ? "full" : "wireframe",
          });
          break;
        case "KeyV": {
          // Cycle forward through the view modes.
          const order = VIEW_MODES.map((mode) => mode.id);
          const next = order[(order.indexOf(settings.viewMode) + 1) % order.length];
          update({ viewMode: next as ViewMode });
          break;
        }
        case "KeyS":
          setSettingsOpen((open) => !open);
          setLightingOpen(false);
          break;
        case "KeyD":
          if (openings) openOpenings();
          break;
        case "KeyL":
          setLightingOpen((open) => !open);
          setSettingsOpen(false);
          setRoomsOpen(false);
          setOpeningsOpen(false);
          break;
        case "KeyM":
          if (rooms.length > 0) setRoomsOpen((open) => !open);
          setOpeningsOpen(false);
          break;
        case "Enter":
          toggleFullscreen();
          break;
        default:
          return;
      }

      event.preventDefault();
    };

    window.addEventListener("keydown", handle);
    return () => window.removeEventListener("keydown", handle);
  }, [
    fill,
    handleFit,
    handleScreenshot,
    hasRoof,
    openOpenings,
    openings,
    pointerLocked,
    rooms.length,
    settings.showRoof,
    settings.viewMode,
    toggleFullscreen,
    update,
  ]);

  // -- Panels are mutually exclusive on narrow viewports ------------------
  const openSettings = useCallback(() => {
    setSettingsOpen((open) => {
      if (!open) {
        setRoomsOpen(false);
        setOpeningsOpen(false);
        setLightingOpen(false);
      }
      return !open;
    });
  }, []);

  const openRooms = useCallback(() => {
    setRoomsOpen((open) => {
      if (!open) {
        setOpeningsOpen(false);
        setSettingsOpen(false);
        setLightingOpen(false);
      }
      return !open;
    });
  }, []);

  const openLighting = useCallback(() => {
    setLightingOpen((open) => {
      if (!open) {
        setSettingsOpen(false);
        setRoomsOpen(false);
        setOpeningsOpen(false);
      }
      return !open;
    });
  }, []);

  const handlePose = useCallback(
    (position: readonly [number, number], heading: number) => {
      setPose({ position, heading });
    },
    [],
  );

  const showWalkPrompt = ready && settings.cameraMode === "walk" && !pointerLocked;

  return (
    <div
      ref={containerRef}
      className={cn(
        "w-full overflow-hidden bg-canvas text-primary antialiased",
        fill ? "absolute inset-0 h-full" : "relative h-screen",
      )}
    >
      {/* ---- Canvas ------------------------------------------------------ */}
      <Canvas
        // `high-performance` asks a dual-GPU laptop for the discrete chip; the
        // default can silently land on integrated graphics and halve the frame
        // rate for no visible reason.
        gl={{ antialias: true, powerPreference: "high-performance" }}
        // Both derived from how many objects the model actually has, not from
        // the settings alone — see lib/viewer/quality.ts.
        dpr={renderQuality.dpr as [number, number]}
        // "percentage" is PCF. r3f's plain `true` means PCFSoftShadowMap,
        // which three r185 deprecated (it logs a warning and uses PCF anyway).
        shadows={renderQuality.shadows ? "percentage" : false}
        camera={{ fov: 55, near: 0.05, far: 1000, position: [8, 6, 8] }}
        // Only redraw when something changed. An architectural model being
        // looked at rather than walked through is a still image, and rendering
        // it 60 times a second drains a laptop battery for nothing. The
        // controllers invalidate on movement, so interaction stays smooth.
        frameloop={settings.cameraMode === "walk" ? "always" : "demand"}
        className="absolute inset-0"
      >
        <RendererSettings shadows={renderQuality.shadows} />
        {/*
          Suspense catches drei's `Environment`, which fetches an HDRI. The
          model itself is loaded outside Suspense so its progress can be shown;
          see the note in `useGLTFModel`.
        */}
        <Suspense fallback={null}>
          <Scene
            scene={model?.scene ?? null}
            parts={model?.parts ?? null}
            settings={settings}
            quality={renderQuality}
            rooms={rooms}
            modelUrl={source.url}
            commandsRef={commandsRef}
            highlightRoom={selectedRoom}
            floorView={floorView}
            onIndexed={setIndex}
            onLockChange={setPointerLocked}
            pointerLocked={pointerLocked}
            onRoomChange={setOccupiedRoom}
            onPose={handlePose}
            onAim={setAim}
            onToggled={handleToggled}
            builtLampScale={
              builtLighting?.interior.enabled ? builtLighting.interior.power_scale : undefined
            }
            onLightInventory={setLightInventory}
            onFps={IS_DEVELOPMENT && settings.showStats ? setFps : undefined}
          />
        </Suspense>
      </Canvas>

      {/* ---- Header ------------------------------------------------------ */}
      <header className="pointer-events-none absolute inset-x-0 top-0 z-30 flex items-start justify-between gap-3 p-4">
        <div className="pointer-events-auto flex items-center gap-2.5 rounded-xl border border-line bg-raised/80 px-3 py-2 backdrop-blur-xl">
          <span className="flex h-6 w-6 items-center justify-center rounded-md border border-line bg-surface text-accent-text">
            <CubeIcon className="h-3.5 w-3.5" />
          </span>
          <div className="min-w-0">
            <p className="truncate text-[13px] font-medium text-primary">
              {source.label}
            </p>
            {ready && index && (
              <p className="font-mono text-[10px] text-tertiary tabular-nums">
                {index.stats.triangles.toLocaleString()} tris ·{" "}
                {index.stats.size[0].toFixed(1)} × {index.stats.size[2].toFixed(1)} m
              </p>
            )}
          </div>
        </div>

        <div className="pointer-events-auto flex items-center gap-2">
          <a
            href={source.url}
            download
            title="Download the GLB"
            className="flex h-9 items-center gap-2 rounded-xl border border-line bg-raised/80 px-3 text-[13px] text-secondary backdrop-blur-xl transition-colors hover:border-line-strong hover:text-primary focus-visible:ring-2 focus-visible:ring-focus focus-visible:outline-none"
          >
            <DownloadIcon className="h-4 w-4" />
            <span className="hidden sm:inline">GLB</span>
          </a>
          <Link
            href={backHref}
            className="flex h-9 items-center rounded-xl border border-line bg-raised/80 px-3 text-[13px] text-secondary backdrop-blur-xl transition-colors hover:border-line-strong hover:text-primary focus-visible:ring-2 focus-visible:ring-focus focus-visible:outline-none"
          >
            {backLabel}
          </Link>
        </div>
      </header>

      {/* ---- Minimap ----------------------------------------------------- */}
      {ready && settings.showMinimap && !settingsOpen && !lightingOpen && (
        <div className="pointer-events-none absolute inset-0 z-10">
          <div className="absolute top-20 right-0">
            <Minimap
              rooms={rooms}
              floors={floors}
              floor={floor}
              position={pose?.position ?? null}
              heading={pose?.heading ?? 0}
              selected={selectedRoom}
              occupied={occupiedRoom}
              onSelect={handleSelectRoom}
            />
          </div>
        </div>
      )}

      {/* ---- Walk prompt ------------------------------------------------- */}
      {showWalkPrompt && (
        <button
          type="button"
          // The one control allowed to take the pointer; see WALK_LOCK_SELECTOR.
          data-walk-lock=""
          onClick={requestLock}
          className="absolute inset-0 z-20 flex cursor-pointer items-center justify-center bg-canvas/45 backdrop-blur-[2px] focus-visible:outline-none"
        >
          <div className="rounded-2xl border border-line bg-raised/90 px-7 py-6 text-center shadow-2xl shadow-black/50 backdrop-blur-xl">
            <span className="mx-auto mb-4 flex h-10 w-10 items-center justify-center rounded-xl border border-line bg-surface text-accent-text">
              <WalkIcon className="h-5 w-5" />
            </span>
            <p className="text-sm font-medium text-primary">Click to look around</p>
            <dl className="mt-4 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5 text-left font-mono text-[11px]">
              <Key>WASD</Key>
              <dd className="text-tertiary">Move</dd>
              <Key>Mouse</Key>
              <dd className="text-tertiary">Look</dd>
              <Key>Shift</Key>
              <dd className="text-tertiary">Run</dd>
              {openings && (
                <>
                  <Key>E</Key>
                  <dd className="text-tertiary">Open or close a door</dd>
                </>
              )}
              <Key>Esc</Key>
              <dd className="text-tertiary">Release the cursor</dd>
            </dl>
          </div>
        </button>
      )}

      {/* ---- Doors, on foot ---------------------------------------------- */}
      {openings && settings.cameraMode === "walk" && pointerLocked && <WalkAim aim={aim} />}
      <p role="status" className="sr-only">
        {announcement}
      </p>

      {/* ---- Panels ------------------------------------------------------ */}
      <OpeningsPanel
        open={openingsOpen}
        openings={openings}
        rooms={rooms}
        base={base}
        floors={floors}
        floor={floor}
        onFloor={handleFloor}
        onClose={() => setOpeningsOpen(false)}
      />

      <RoomNavigator
        open={roomsOpen}
        rooms={rooms}
        floors={floors}
        floor={floor}
        onFloor={handleFloor}
        floorView={floorView}
        onFloorView={handleFloorView}
        onStand={handleStand}
        walking={settings.cameraMode === "walk"}
        selected={selectedRoom}
        occupied={occupiedRoom}
        onSelect={handleSelectRoom}
        onClear={handleClearRoom}
        onClose={() => setRoomsOpen(false)}
      />

      <SettingsPanel
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        stats={index?.stats ?? null}
        detectionRatio={quality.ratio}
        isDevelopment={IS_DEVELOPMENT}
      />

      <LightingPanel
        open={lightingOpen}
        onClose={() => setLightingOpen(false)}
        built={builtLighting}
        fileSun={fileSun}
        lampCount={lightInventory?.lamps ?? null}
        lampBudget={renderQuality.shadowMapSize >= 2048 ? LAMP_BUDGET : LAMP_BUDGET_REDUCED}
      />

      {/* ---- Toolbar ----------------------------------------------------- */}
      <Toolbar
        settings={settings}
        onUpdate={update}
        onFit={handleFit}
        onScreenshot={handleScreenshot}
        onToggleFullscreen={toggleFullscreen}
        onToggleSettings={openSettings}
        onToggleRooms={openRooms}
        onToggleOpenings={openOpenings}
        openingsOpen={openingsOpen}
        hasOpenings={openings !== null}
        onToggleLighting={openLighting}
        lightingOpen={lightingOpen}
        isFullscreen={isFullscreen}
        settingsOpen={settingsOpen}
        roomsOpen={roomsOpen}
        hasRoof={hasRoof}
        hasRooms={rooms.length > 0}
        hasFloors={floors.length > 1}
        disabled={!ready}
      />

      {/* ---- Diagnostics -------------------------------------------------- */}
      {IS_DEVELOPMENT && settings.showStats && ready && (
        <div className="pointer-events-none absolute bottom-4 left-4 z-20 rounded-lg border border-line bg-raised/85 px-2.5 py-1.5 font-mono text-[11px] text-secondary tabular-nums backdrop-blur-xl">
          <span className={fps < 30 ? "text-warning-text" : "text-success-text"}>
            {fps.toFixed(0)} fps
          </span>
          {index && <span className="ml-2 text-tertiary">{index.stats.meshes} meshes</span>}
        </div>
      )}

      {/* ---- Toast --------------------------------------------------------- */}
      {toast && (
        <div
          role="status"
          className="animate-rise-in pointer-events-none absolute bottom-24 left-1/2 z-30 -translate-x-1/2 rounded-lg border border-line bg-raised/95 px-3.5 py-2 text-[13px] text-primary shadow-xl backdrop-blur-xl"
        >
          {toast}
        </div>
      )}

      {/* ---- Loading / error ------------------------------------------------ */}
      <LoadingOverlay state={state} onRetry={retry}>
        <Link
          href={backHref}
          className="rounded-lg border border-line px-4 py-2 text-sm font-medium text-secondary transition-colors hover:border-line-strong hover:text-primary focus-visible:ring-2 focus-visible:ring-focus focus-visible:outline-none"
        >
          {backLabel}
        </Link>
      </LoadingOverlay>
    </div>
  );
}

/**
 * The point E and a click act on, and what they would do to what is there.
 *
 * Pointer lock hides the cursor, so the middle of the view needs a mark; it is
 * outlined in both tones to show on a white wall and in a dark doorway alike.
 */
function WalkAim({ aim }: { aim: Aim | null }) {
  const noun = aim?.opening.part === "window_sash" ? "window" : "door";
  return (
    <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center">
      <span
        aria-hidden
        className={cn(
          "h-1.5 w-1.5 rounded-full bg-white ring-1 ring-black/60 transition-opacity",
          aim ? "opacity-100" : "opacity-50",
        )}
      />
      {aim && (
        <p className="absolute top-1/2 mt-5 flex items-center gap-2 rounded-lg border border-line bg-raised/95 px-2.5 py-1.5 text-[13px] text-primary shadow-xl backdrop-blur-xl">
          {aim.waiting ? (
            `Step away to let the ${noun} close`
          ) : (
            <>
              <kbd className="rounded border border-line bg-surface-hover px-1.5 py-0.5 font-mono text-[11px] text-secondary">
                {aim.key ? "E" : "Click"}
              </kbd>
              {aim.open ? "Close" : "Open"} {noun}
            </>
          )}
        </p>
      )}
    </div>
  );
}

function Key({ children }: { children: React.ReactNode }) {
  return (
    <dt className="rounded border border-line bg-surface-hover px-1.5 py-0.5 text-center text-secondary">
      {children}
    </dt>
  );
}
