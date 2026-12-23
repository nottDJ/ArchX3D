"use client";

/**
 * ArchX3D — Viewer panel controls
 * ===============================
 * The labelled slider, toggle, field and section the viewer's side panels are
 * built from. Shared by `SettingsPanel` and `LightingPanel` so the two panels
 * look and behave as one design rather than two.
 *
 * Plain inputs underneath: a native range and checkbox are keyboard- and
 * screen-reader-accessible for free, and the styling is all this adds.
 */

export function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section>
      <h3 className="mb-3 font-mono text-[10px] tracking-widest text-tertiary uppercase">
        {title}
      </h3>
      <div className="space-y-4">{children}</div>
    </section>
  );
}

export function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <div>
      <label className="mb-1.5 block text-[13px] text-secondary">{label}</label>
      {children}
      {hint && <p className="mt-1 text-[11px] leading-relaxed text-tertiary">{hint}</p>}
    </div>
  );
}

export function Slider({
  label,
  value,
  unit,
  bounds,
  onChange,
  hint,
  format,
}: {
  label: string;
  value: number;
  unit: string;
  bounds: { min: number; max: number; step: number };
  onChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
  hint?: string;
  format?: (value: number) => string;
}) {
  return (
    <div>
      <div className="mb-1.5 flex items-baseline justify-between gap-2">
        <label className="text-[13px] text-secondary">{label}</label>
        <span className="font-mono text-[11px] text-tertiary tabular-nums">
          {format ? format(value) : value.toFixed(2)}
          {unit && ` ${unit}`}
        </span>
      </div>
      <input
        type="range"
        min={bounds.min}
        max={bounds.max}
        step={bounds.step}
        value={value}
        onChange={onChange}
        aria-label={label}
        className="h-1 w-full cursor-pointer appearance-none rounded-full bg-surface-active accent-(--accent-solid) focus-visible:ring-2 focus-visible:ring-focus focus-visible:outline-none"
      />
      {hint && <p className="mt-1 text-[11px] leading-relaxed text-tertiary">{hint}</p>}
    </div>
  );
}

export function Toggle({
  label,
  checked,
  onChange,
  hint,
  disabled,
}: {
  label: string;
  checked: boolean;
  onChange: () => void;
  hint?: string;
  disabled?: boolean;
}) {
  return (
    <div>
      <label
        className={[
          "flex items-center justify-between gap-3",
          disabled ? "cursor-not-allowed opacity-45" : "cursor-pointer",
        ].join(" ")}
      >
        <span className="text-[13px] text-secondary">{label}</span>
        <span className="relative inline-flex shrink-0">
          <input
            type="checkbox"
            checked={checked}
            disabled={disabled}
            onChange={onChange}
            className="peer sr-only"
          />
          <span className="block h-5 w-9 rounded-full bg-surface-active transition-colors peer-checked:bg-accent-solid peer-focus-visible:ring-2 peer-focus-visible:ring-focus" />
          <span className="pointer-events-none absolute top-0.5 left-0.5 block h-4 w-4 rounded-full bg-white transition-transform peer-checked:translate-x-4" />
        </span>
      </label>
      {hint && <p className="mt-1 text-[11px] leading-relaxed text-tertiary">{hint}</p>}
    </div>
  );
}
