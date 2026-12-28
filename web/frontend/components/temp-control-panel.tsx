"use client";

/**
 * Right Panel: Machined Heating / Cooling Controls + BAQOOL Construction Recommendations
 * Powered by Surajmaurya1/easyui/alert, Surajmaurya1/easyui/skeleton, and bespoke PrecisionSlider.
 */
import React from "react";
import { motion } from "framer-motion";
import { Flame, Plus, RotateCcw, Snowflake, Wrench } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { PrecisionSlider } from "@/components/ui/precision-slider";
import { Skeleton, SkeletonReveal, SkeletonText } from "@/components/ui/skeleton";
import type { RecommendationAction, SimState, ThermalMode } from "@/lib/types";

interface TempControlPanelProps {
  loading: boolean;
  isSimulating: boolean;
  sim: SimState | null;
  mode: ThermalMode;
  outdoorTemp: number;
  sourceTemp: number;
  grilleFilter: boolean;
  extraGrilles: Record<string, number>;
  extraJintsuko: number[];
  onModeChange: (mode: ThermalMode) => void;
  onOutdoorChange: (v: number) => void;
  onSourceChange: (v: number) => void;
  onFilterChange: (v: boolean) => void;
  onApplyRecommendation: (action: RecommendationAction) => void;
  onResetAll: () => void;
}

export function TempControlPanel({
  loading,
  isSimulating,
  sim,
  mode,
  outdoorTemp,
  sourceTemp,
  grilleFilter,
  extraGrilles,
  extraJintsuko,
  onModeChange,
  onOutdoorChange,
  onSourceChange,
  onFilterChange,
  onApplyRecommendation,
  onResetAll,
}: TempControlPanelProps) {
  const isCooling = mode === "cooling";
  const totalAddedGrilles = Object.values(extraGrilles).reduce((a, b) => a + b, 0);
  const hasModifications = totalAddedGrilles > 0 || extraJintsuko.length > 0 || grilleFilter;

  return (
    <aside className="flex h-full w-[372px] shrink-0 flex-col border-l border-border/80 bg-surface xl:w-[408px]">
      {/* Mode Switcher + Machined Temperature Faders */}
      <div className="border-b border-border/80 px-4 pb-4 pt-3.5">
        {/* Spring Sliding Mode Segmented Control */}
        <div className="relative grid grid-cols-2 rounded-xl bg-subtle p-1">
          {(["heating", "cooling"] as ThermalMode[]).map((m) => {
            const active = mode === m;
            return (
              <button
                key={m}
                type="button"
                disabled={loading || !sim}
                onClick={() => onModeChange(m)}
                className={`relative z-10 flex items-center justify-center gap-1.5 rounded-lg py-2 text-xs font-semibold transition-colors disabled:opacity-50 ${
                  active
                    ? m === "cooling"
                      ? "text-sky-700 dark:text-sky-400"
                      : "text-[#D9532F]"
                    : "text-muted-foreground hover:text-foreground"
                }`}
              >
                {active && (
                  <motion.span
                    layoutId="thermal-mode-pill"
                    transition={{ type: "spring", stiffness: 450, damping: 35 }}
                    className="absolute inset-0 rounded-lg bg-surface shadow-[0_1px_3px_rgba(0,0,0,0.08)] ring-1 ring-black/[0.04] dark:ring-white/10"
                  />
                )}
                {m === "heating" ? (
                  <Flame className="relative z-10 h-3.5 w-3.5" />
                ) : (
                  <Snowflake className="relative z-10 h-3.5 w-3.5" />
                )}
                <span className="relative z-10">{m === "heating" ? "暖房" : "冷房"}</span>
              </button>
            );
          })}
        </div>

        <SkeletonReveal
          loading={loading}
          skeleton={
            <div className="mt-5 space-y-5">
              <div className="space-y-2">
                <div className="flex justify-between">
                  <Skeleton className="h-3 w-20" />
                  <Skeleton className="h-3.5 w-14" />
                </div>
                <Skeleton className="h-1.5 w-full rounded-full" />
              </div>
              <div className="space-y-2">
                <div className="flex justify-between">
                  <Skeleton className="h-3 w-28" />
                  <Skeleton className="h-3.5 w-14" />
                </div>
                <Skeleton className="h-1.5 w-full rounded-full" />
              </div>
            </div>
          }
        >
          {sim ? (
            <div className="mt-4 space-y-4">
              <PrecisionSlider
                label="設計外気温"
                sublabel={isCooling ? "夏季" : "冬季"}
                value={outdoorTemp}
                min={isCooling ? 24 : -20}
                max={isCooling ? 40 : 15}
                step={0.5}
                tone={isCooling ? "cool" : "warm"}
                ticks={
                  isCooling
                    ? [
                        { value: 24, label: "24°" },
                        { value: 30, label: "30°" },
                        { value: 35, label: "35°" },
                        { value: 40, label: "40°" },
                      ]
                    : [
                        { value: -20, label: "-20°" },
                        { value: -10, label: "-10°" },
                        { value: 0, label: "0°" },
                        { value: 15, label: "+15°" },
                      ]
                }
                onChange={onOutdoorChange}
              />

              <PrecisionSlider
                label={isCooling ? "メイン冷房AC設定" : "床下熱源室温度"}
                sublabel={isCooling ? "2.8kW" : "正圧室"}
                value={sourceTemp}
                min={isCooling ? 18 : 22}
                max={isCooling ? 30 : 40}
                step={0.5}
                tone={isCooling ? "cool" : "warm"}
                ticks={
                  isCooling
                    ? [
                        { value: 18, label: "18°" },
                        { value: 24, label: "24°" },
                        { value: 27, label: "27°" },
                        { value: 30, label: "30°" },
                      ]
                    : [
                        { value: 22, label: "22°" },
                        { value: 26, label: "26°AC" },
                        { value: 32, label: "32°放熱" },
                        { value: 40, label: "40°" },
                      ]
                }
                onChange={onSourceChange}
              />

              {!isCooling && (
                <label className="flex cursor-pointer items-center justify-between rounded-xl border border-border/70 bg-subtle/40 px-3 py-2 text-[11.5px] transition-colors hover:bg-subtle/75">
                  <span className="text-foreground/80">フィルター目詰まり試算 (×0.47)</span>
                  <input
                    type="checkbox"
                    checked={grilleFilter}
                    onChange={(e) => onFilterChange(e.target.checked)}
                    className="h-3.5 w-3.5 cursor-pointer accent-[#D9532F]"
                  />
                </label>
              )}
            </div>
          ) : (
            <p className="mt-3 text-xs text-muted">
              図面を添付するとリアルタイム温度調節が有効になります。
            </p>
          )}
        </SkeletonReveal>
      </div>

      {/* Recommendations Header */}
      <div className="flex items-center justify-between border-b border-border/80 px-4 py-2.5">
        <div className="flex items-center gap-1.5">
          <Wrench className="h-3.5 w-3.5 text-[#D9532F]" />
          <span className="text-[11.5px] font-semibold tracking-tight text-foreground">
            設計改善・施工推奨事項
          </span>
          {sim && (
            <span className="rounded-full bg-subtle px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground tabular-nums">
              {sim.recommendations.length}
            </span>
          )}
        </div>
        {sim && (
          <button
            type="button"
            onClick={onResetAll}
            title="初期条件へリセット"
            className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-[11px] text-muted-foreground transition-colors hover:bg-subtle hover:text-foreground"
          >
            <RotateCcw className="h-3 w-3" />
            <span>リセット</span>
          </button>
        )}
      </div>

      {/* Active trial badges */}
      {hasModifications && (
        <div className="flex flex-wrap items-center gap-1.5 border-b border-border/80 bg-subtle/45 px-4 py-2 text-[10.5px]">
          <span className="font-medium text-muted-foreground">仮試算適用中:</span>
          {totalAddedGrilles > 0 && (
            <span className="rounded-md bg-[#D9532F]/12 px-2 py-0.5 font-mono font-semibold text-[#C44421]">
              床ガラリ +{totalAddedGrilles}
            </span>
          )}
          {extraJintsuko.length > 0 && (
            <span className="rounded-md bg-amber-500/15 px-2 py-0.5 font-mono font-semibold text-amber-800 dark:text-amber-300">
              人通口 +{extraJintsuko.length}
            </span>
          )}
        </div>
      )}

      {/* Recommendations List (Surajmaurya1/easyui/alert + SkeletonReveal) */}
      <div className="flex-1 overflow-y-auto p-4">
        <SkeletonReveal
          loading={loading || (isSimulating && !sim)}
          skeleton={
            <div className="space-y-3">
              {[0, 1, 2].map((i) => (
                <div
                  key={i}
                  className="space-y-2.5 rounded-xl border border-border bg-background/60 p-4"
                >
                  <Skeleton className="h-3.5 w-24" />
                  <SkeletonText lines={2} />
                </div>
              ))}
            </div>
          }
        >
          {!sim ? (
            <Alert tone="neutral">
              <AlertTitle className="text-xs">図面データ待機中</AlertTitle>
              <AlertDescription className="text-xs">
                左側から物件を選択するか、図面をドロップすると人通口・床ガラリの具体的な推奨事項が表示されます。
              </AlertDescription>
            </Alert>
          ) : (
            <div className="space-y-2.5">
              {sim.recommendations.map((rec) => (
                <Alert key={rec.id} tone={rec.tone} className="p-3.5 text-xs">
                  <div className="mb-1 flex items-center gap-1.5">
                    <span className="inline-block rounded bg-black/[0.05] px-1.5 py-0.5 font-mono text-[9.5px] font-semibold tracking-wide dark:bg-white/10">
                      {rec.category}
                    </span>
                  </div>
                  <AlertTitle className="text-[12px] font-semibold leading-snug">
                    {rec.title}
                  </AlertTitle>
                  <AlertDescription className="mt-1 text-[11px] leading-relaxed">
                    {rec.description}
                  </AlertDescription>
                  {rec.action && (
                    <div className="mt-2.5">
                      <button
                        type="button"
                        disabled={isSimulating}
                        onClick={() => onApplyRecommendation(rec.action!)}
                        className="inline-flex items-center gap-1 rounded-lg border border-black/10 bg-white/90 px-2.5 py-1 text-[11px] font-semibold text-neutral-900 shadow-[0_1px_2px_rgba(0,0,0,0.05)] transition hover:bg-white active:scale-95 disabled:opacity-50 dark:border-white/15 dark:bg-neutral-900/90 dark:text-neutral-100"
                      >
                        <Plus className="h-3 w-3 text-[#D9532F]" />
                        <span>{rec.action.label}</span>
                      </button>
                    </div>
                  )}
                </Alert>
              ))}
            </div>
          )}
        </SkeletonReveal>
      </div>
    </aside>
  );
}
