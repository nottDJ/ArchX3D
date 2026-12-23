"use client";

/**
 * ArchX3D — Lighting panel
 * ========================
 * Every lighting control the viewer has, in one side panel, with presets on
 * top so the common case is one click.
 *
 * Presets first
 * -------------
 * Most people want "make it evening", not eleven sliders. The presets are the
 * same ones the Blender build uses (`modules/lighting_presets.json`), so
 * "Night" here looks like a model built with `--lighting night`. "As built"
 * returns to exactly how this model was lit when it was generated. Touching
 * any slider turns the preset into "Custom" — the chip says so, rather than
 * leaving "Night" highlighted over a scene that is no longer night.
 *
 * Live
 * ----
 * Like the settings panel, every control writes straight to the store and the
 * next frame shows it; lighting is judged by looking, not by applying.
 */

import { useCallback } from "react";

import { useViewerSettings } from "@/hooks/useViewerSettings";
import {
  lightingEdit,
  modelSettings,
  NAMED_PRESETS,
  presetLabel,
  presetSettings,
  type LightingValues,
  type NamedPreset,
} from "@/lib/viewer/lighting";
import { SETTING_BOUNDS, type NumericSetting } from "@/lib/viewer/settings";
import type { EnvironmentPreset, ManifestLighting, ToneMappingMode } from "@/types/viewer";
import { ENVIRONMENT_PRESETS, TONE_MAPPINGS } from "@/types/viewer";
import { Field, Section, Slider, Toggle } from "./controls";
import { CloseIcon } from "./icons";
import type { FileSun } from "./LightRig";

export interface LightingPanelProps {
  readonly open: boolean;
  readonly onClose: () => void;
  /** The lighting the model was built with (manifest 1.2+), or `null`. */
  readonly built: ManifestLighting | null;
  /** The file's own sun, for "As built" on an older model. */
  readonly fileSun: FileSun | null;
  /** How many lamps the model carries, once known. */
  readonly lampCount: number | null;
  /** How many of them are rendered at once. */
  readonly lampBudget: number;
}

const TONE_LABELS: Record<ToneMappingMode, string> = {
  aces: "ACES Filmic",
  agx: "AgX",
  neutral: "Neutral",
  linear: "Linear (none)",
};

const COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];

/** "135° SE" — relative to the drawing's up, which is all a DXF can say. */
function bearing(degrees: number): string {
  return `${Math.round(degrees)}° ${COMPASS[Math.round(degrees / 45) % 8]}`;
}

export function LightingPanel({
  open,
  onClose,
  built,
  fileSun,
  lampCount,
  lampBudget,
}: LightingPanelProps) {
  const { settings, update } = useViewerSettings();

  const edit = useCallback(
    (patch: Partial<LightingValues>) => update(lightingEdit(patch)),
    [update],
  );

  const setNumber = useCallback(
    (key: NumericSetting & keyof LightingValues) =>
      (event: React.ChangeEvent<HTMLInputElement>) =>
        edit({ [key]: Number(event.target.value) } as Partial<LightingValues>),
    [edit],
  );

  const choose = useCallback(
    (id: NamedPreset | "model") =>
      update(id === "model" ? modelSettings(built, fileSun) : presetSettings(id, built)),
    [update, built, fileSun],
  );

  if (!open) return null;

  const presets: ReadonlyArray<{ id: NamedPreset | "model"; label: string }> = [
    { id: "model", label: presetLabel("model") },
    ...NAMED_PRESETS,
  ];

  return (
    <aside
      aria-label="Lighting"
      className="scroll-slim pointer-events-auto absolute top-0 right-0 bottom-0 z-30 w-[min(20rem,100vw)] overflow-y-auto border-l border-line bg-raised/95 backdrop-blur-xl"
    >
      <header className="sticky top-0 z-10 flex items-center justify-between border-b border-line-subtle bg-raised/95 px-5 py-4 backdrop-blur-xl">
        <div>
          <h2 className="text-sm font-semibold text-primary">Lighting</h2>
          <p className="text-[11px] text-tertiary">{presetLabel(settings.lightingPreset)}</p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close lighting"
          className="flex h-7 w-7 items-center justify-center rounded-lg text-tertiary transition-colors hover:bg-surface-hover hover:text-primary focus-visible:ring-2 focus-visible:ring-focus focus-visible:outline-none"
        >
          <CloseIcon className="h-4 w-4" />
        </button>
      </header>

      <div className="space-y-7 px-5 py-5">
        {/* ---- Presets --------------------------------------------------- */}
        <Section title="Presets">
          <div role="radiogroup" aria-label="Lighting preset" className="grid grid-cols-2 gap-1.5">
            {presets.map((preset) => {
              const active = settings.lightingPreset === preset.id;
              return (
                <button
                  key={preset.id}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  onClick={() => choose(preset.id)}
                  title={
                    preset.id === "model"
                      ? built
                        ? `The lighting this model was built with (${built.preset})`
                        : "This model's own lighting"
                      : `${preset.label}, the same preset the 3D build uses`
                  }
                  className={[
                    "h-8 rounded-lg border px-2.5 text-left text-[12px] font-medium transition-colors focus-visible:ring-2 focus-visible:ring-focus focus-visible:outline-none",
                    active
                      ? "border-accent-solid/60 bg-accent-solid/15 text-accent-text"
                      : "border-line text-secondary hover:border-line-strong hover:text-primary",
                  ].join(" ")}
                >
                  {preset.label}
                </button>
              );
            })}
          </div>
          {settings.lightingPreset === "custom" && (
            <p className="text-[11px] leading-relaxed text-tertiary">
              Custom — adjusted by hand. Pick a preset to start over.
            </p>
          )}
        </Section>

        {/* ---- Sun ------------------------------------------------------- */}
        <Section title="Sun">
          <Toggle
            label="Sunlight"
            checked={settings.sunEnabled}
            onChange={() => edit({ sunEnabled: !settings.sunEnabled })}
          />
          <Slider
            label="Direction"
            value={settings.sunAzimuth}
            unit=""
            format={bearing}
            bounds={SETTING_BOUNDS.sunAzimuth}
            onChange={setNumber("sunAzimuth")}
            hint="Bearing from the top of the drawing"
          />
          <Slider
            label="Height"
            value={settings.sunElevation}
            unit="°"
            format={(v) => v.toFixed(0)}
            bounds={SETTING_BOUNDS.sunElevation}
            onChange={setNumber("sunElevation")}
            hint="Low for long evening shadows, high for noon"
          />
          <Slider
            label="Strength"
            value={settings.sunIntensity}
            unit=""
            bounds={SETTING_BOUNDS.sunIntensity}
            onChange={setNumber("sunIntensity")}
          />
          <Slider
            label="Colour"
            value={settings.sunTemperature}
            unit="K"
            format={(v) => v.toFixed(0)}
            bounds={SETTING_BOUNDS.sunTemperature}
            onChange={setNumber("sunTemperature")}
            hint="Lower is warmer"
          />
        </Section>

        {/* ---- Sky and surroundings --------------------------------------- */}
        <Section title="Sky and surroundings">
          <Slider
            label="Sky fill"
            value={settings.skyIntensity}
            unit=""
            bounds={SETTING_BOUNDS.skyIntensity}
            onChange={setNumber("skyIntensity")}
          />
          <Slider
            label="Sky colour"
            value={settings.skyTemperature}
            unit="K"
            format={(v) => v.toFixed(0)}
            bounds={SETTING_BOUNDS.skyTemperature}
            onChange={setNumber("skyTemperature")}
          />
          <Field label="Environment" hint="Drives reflections, not the background">
            <select
              value={settings.environment}
              onChange={(event) => edit({ environment: event.target.value as EnvironmentPreset })}
              className="h-8 w-full cursor-pointer rounded-lg border border-line bg-surface px-2.5 text-[13px] text-primary focus-visible:ring-2 focus-visible:ring-focus focus-visible:outline-none"
            >
              {ENVIRONMENT_PRESETS.map((preset) => (
                <option key={preset} value={preset} className="bg-raised">
                  {preset[0].toUpperCase() + preset.slice(1)}
                </option>
              ))}
            </select>
          </Field>
          <Slider
            label="Ambient"
            value={settings.ambientIntensity}
            unit=""
            bounds={SETTING_BOUNDS.ambientIntensity}
            onChange={setNumber("ambientIntensity")}
          />
        </Section>

        {/* ---- Lamps ----------------------------------------------------- */}
        <Section title="Lamps">
          <Toggle
            label="Interior lamps"
            checked={settings.interiorLights}
            onChange={() => edit({ interiorLights: !settings.interiorLights })}
            hint={
              lampCount === null
                ? undefined
                : lampCount === 0
                  ? "This model has no lamps"
                  : lampCount > lampBudget
                    ? `${lampCount} in the model; the ${lampBudget} nearest you are lit at a time`
                    : `${lampCount} in the model`
            }
          />
          <Slider
            label="Brightness"
            value={settings.interiorIntensity}
            unit="×"
            bounds={SETTING_BOUNDS.interiorIntensity}
            onChange={setNumber("interiorIntensity")}
          />
          <Toggle
            label="Recolour lamps"
            checked={settings.interiorTint}
            onChange={() => edit({ interiorTint: !settings.interiorTint })}
            hint="Off keeps each lamp's modelled colour"
          />
          {settings.interiorTint && (
            <Slider
              label="Lamp colour"
              value={settings.interiorTemperature}
              unit="K"
              format={(v) => v.toFixed(0)}
              bounds={SETTING_BOUNDS.interiorTemperature}
              onChange={setNumber("interiorTemperature")}
            />
          )}
          <Toggle
            label="Headlight"
            checked={settings.headlight}
            onChange={() => edit({ headlight: !settings.headlight })}
            hint="A soft light that moves with you — for dark corners"
          />
        </Section>

        {/* ---- Camera ---------------------------------------------------- */}
        <Section title="Camera">
          <Slider
            label="Exposure"
            value={settings.exposure}
            unit=""
            bounds={SETTING_BOUNDS.exposure}
            onChange={setNumber("exposure")}
          />
          <Field label="Tone mapping">
            <select
              value={settings.toneMapping}
              onChange={(event) => edit({ toneMapping: event.target.value as ToneMappingMode })}
              className="h-8 w-full cursor-pointer rounded-lg border border-line bg-surface px-2.5 text-[13px] text-primary focus-visible:ring-2 focus-visible:ring-focus focus-visible:outline-none"
            >
              {TONE_MAPPINGS.map((mode) => (
                <option key={mode} value={mode} className="bg-raised">
                  {TONE_LABELS[mode]}
                </option>
              ))}
            </select>
          </Field>
        </Section>

        <button
          type="button"
          onClick={() => choose("model")}
          className="w-full rounded-lg border border-line px-4 py-2 text-[13px] font-medium text-secondary transition-colors hover:border-line-strong hover:text-primary focus-visible:ring-2 focus-visible:ring-focus focus-visible:outline-none"
        >
          Reset to as built
        </button>
      </div>
    </aside>
  );
}
