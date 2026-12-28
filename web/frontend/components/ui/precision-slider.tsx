"use client";

/**
 * Bespoke Dieter-Rams-inspired machined architectural fader with calibrated ticks and micro-steppers.
 */
import React from "react";
import { Minus, Plus } from "lucide-react";
import { cn } from "@/lib/utils";

interface PrecisionSliderProps {
  label: string;
  sublabel?: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  unit?: string;
  tone?: "warm" | "cool";
  ticks?: Array<{ value: number; label: string }>;
  onChange: (v: number) => void;
}

export function PrecisionSlider({
  label,
  sublabel,
  value,
  min,
  max,
  step = 0.5,
  unit = "℃",
  tone = "warm",
  ticks = [],
  onChange,
}: PrecisionSliderProps) {
  const pct = Math.max(0, Math.min(100, ((value - min) / (max - min)) * 100));
  const fillBg = tone === "cool" ? "bg-sky-600 dark:bg-sky-500" : "bg-[#D9532F] dark:bg-accent";
  const ringTone = tone === "cool" ? "border-sky-600 dark:border-sky-400" : "border-[#D9532F] dark:border-accent";

  const nudge = (delta: number) => {
    const next = Math.round(Math.max(min, Math.min(max, value + delta)) * 10) / 10;
    onChange(next);
  };

  return (
    <div className="group select-none">
      {/* Label + Numeric Readout + Micro Steppers */}
      <div className="mb-2 flex items-baseline justify-between gap-2">
        <div className="flex items-baseline gap-1.5">
          <span className="text-[11.5px] font-medium tracking-tight text-foreground/85">
            {label}
          </span>
          {sublabel && (
            <span className="text-[10px] text-muted-foreground">{sublabel}</span>
          )}
        </div>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => nudge(-step)}
            aria-label="減少"
            className="flex h-5 w-5 items-center justify-center rounded border border-transparent text-muted-foreground opacity-60 transition hover:border-border hover:bg-subtle hover:text-foreground hover:opacity-100"
          >
            <Minus className="h-2.5 w-2.5" />
          </button>
          <span className="min-w-[54px] text-right font-mono text-[14px] font-semibold tracking-tight text-foreground tabular-nums">
            {value.toFixed(1)}
            <span className="ml-0.5 text-[10.5px] font-normal text-muted-foreground">{unit}</span>
          </span>
          <button
            type="button"
            onClick={() => nudge(step)}
            aria-label="増加"
            className="flex h-5 w-5 items-center justify-center rounded border border-transparent text-muted-foreground opacity-60 transition hover:border-border hover:bg-subtle hover:text-foreground hover:opacity-100"
          >
            <Plus className="h-2.5 w-2.5" />
          </button>
        </div>
      </div>

      {/* Custom Machined Track + Thumb */}
      <div className="relative flex h-5 items-center">
        <div className="relative h-[3px] w-full overflow-hidden rounded-full bg-border/90">
          <div
            className={cn("h-full rounded-full transition-[width] duration-75", fillBg)}
            style={{ width: `${pct}%` }}
          />
        </div>

        {/* Visual precision thumb */}
        <div
          className={cn(
            "pointer-events-none absolute top-1/2 h-3.5 w-3.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 bg-white shadow-[0_1px_4px_rgba(0,0,0,0.22)] transition-transform duration-100 group-hover:scale-110 dark:bg-neutral-950",
            ringTone
          )}
          style={{ left: `${pct}%` }}
        />

        {/* Accessible native range input overlay */}
        <input
          type="range"
          min={min}
          max={max}
          step={step}
          value={value}
          onChange={(e) => onChange(Number(e.target.value))}
          className="absolute inset-0 h-full w-full cursor-pointer opacity-0"
        />
      </div>

      {/* Calibrated physical reference ticks */}
      {ticks.length > 0 && (
        <div className="relative mt-0.5 h-3.5">
          {ticks.map((tk) => {
            const tp = Math.max(0, Math.min(100, ((tk.value - min) / (max - min)) * 100));
            const isNear = Math.abs(tk.value - value) < step * 1.1;
            return (
              <button
                key={tk.value}
                type="button"
                onClick={() => onChange(tk.value)}
                style={{ left: `${tp}%` }}
                className={cn(
                  "absolute -translate-x-1/2 font-mono text-[9.5px] transition-colors",
                  tp <= 4 && "translate-x-0",
                  tp >= 96 && "-translate-x-full",
                  isNear
                    ? "font-semibold text-foreground"
                    : "text-muted-foreground/65 hover:text-foreground"
                )}
              >
                {tk.label}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
