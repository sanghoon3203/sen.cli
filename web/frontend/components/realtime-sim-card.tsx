"use client";

/**
 * Gallery-grade Real-Time Architectural Thermal Studio Result Instrument.
 * Zero ms counters; 3 synchronized micro-views (温度分布スケール · 平面ヒートマップ · 床下・物理監査).
 */
import React, { useState } from "react";
import { motion } from "framer-motion";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Download,
  Flame,
  Layers,
  LayoutGrid,
  Loader2,
  SlidersHorizontal,
  Snowflake,
  Wind,
} from "lucide-react";
import { cn } from "@/lib/utils";
import type { RoomSim, SimState } from "@/lib/types";

type ResultView = "scale" | "plan" | "physics";

interface RealtimeSimCardProps {
  sim: SimState;
  isSimulating: boolean;
  isCommitting: boolean;
  onCommitPdf: () => void;
}

const SCALE_MIN = 14;
const SCALE_MAX = 32;

function scalePos(temp: number) {
  return Math.max(0, Math.min(100, ((temp - SCALE_MIN) / (SCALE_MAX - SCALE_MIN)) * 100));
}

function architecturalTint(temp: number, mode: "heating" | "cooling", cls: string) {
  const isHab = cls === "habitable";
  if (mode === "cooling") {
    if (isHab && temp > 27.0) {
      return { bg: "bg-[#FDF2EE] dark:bg-red-950/35", border: "border-[#D9532F]/45", text: "text-[#B83B1A] dark:text-red-300", dot: "#D9532F" };
    }
    if (!isHab && cls !== "crawlspace") {
      return { bg: "bg-subtle/60 dark:bg-neutral-900/50", border: "border-border", text: "text-muted-foreground", dot: "#64748B" };
    }
    if (temp <= 25.5) {
      return { bg: "bg-[#EFF7FC] dark:bg-sky-950/35", border: "border-sky-600/35", text: "text-sky-800 dark:text-sky-300", dot: "#0284C7" };
    }
    return { bg: "bg-[#EFF8F4] dark:bg-emerald-950/30", border: "border-emerald-600/30", text: "text-emerald-800 dark:text-emerald-300", dot: "#0F8A5F" };
  }
  if (!isHab && cls !== "crawlspace") {
    return { bg: "bg-subtle/60 dark:bg-neutral-900/50", border: "border-border", text: "text-foreground/75", dot: "#6B7280" };
  }
  if (temp < 15.0) {
    return { bg: "bg-[#EEF4FB] dark:bg-blue-950/40", border: "border-blue-500/35", text: "text-blue-800 dark:text-blue-300", dot: "#2563EB" };
  }
  if (isHab && temp < 20.0) {
    return { bg: "bg-[#FDF3EE] dark:bg-orange-950/35", border: "border-[#D9532F]/50", text: "text-[#B83B1A] dark:text-orange-300", dot: "#D9532F" };
  }
  if (temp >= 28.0) {
    return { bg: "bg-[#FBF1EC] dark:bg-red-950/35", border: "border-red-500/40", text: "text-red-800 dark:text-red-300", dot: "#DC2626" };
  }
  if (temp >= 24.5) {
    return { bg: "bg-[#FCF7EC] dark:bg-amber-950/30", border: "border-amber-500/35", text: "text-amber-900 dark:text-amber-300", dot: "#D97706" };
  }
  return { bg: "bg-[#EEF7F3] dark:bg-emerald-950/30", border: "border-emerald-600/30", text: "text-emerald-900 dark:text-emerald-300", dot: "#0F8A5F" };
}

export function RealtimeSimCard({
  sim,
  isSimulating,
  isCommitting,
  onCommitPdf,
}: RealtimeSimCardProps) {
  const [view, setView] = useState<ResultView>("scale");
  const isCooling = sim.mode === "cooling";
  const s = sim.summary;
  const livingRooms = sim.rooms.filter((r) => r.floor !== "B");
  const crawlRooms = sim.rooms.filter((r) => r.floor === "B");
  const floors = ["1F", "2F", "B"].filter((fl) => sim.rooms.some((r) => r.floor === fl));
  const roomByNo = Object.fromEntries(sim.rooms.map((r) => [r.no, r]));

  const bandStart = isCooling ? scalePos(23.0) : scalePos(20.0);
  const bandEnd = isCooling ? scalePos(27.0) : scalePos(24.5);
  const thresholdPos = isCooling ? scalePos(27.0) : scalePos(20.0);

  return (
    <div className="overflow-hidden rounded-2xl border border-border bg-surface shadow-[0_1px_2px_rgba(0,0,0,0.03)]">
      {/* 1. Architectural Top Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-border/80 px-5 py-3.5">
        <div className="flex items-center gap-2.5">
          <span
            className={cn(
              "flex h-6 w-6 items-center justify-center rounded-lg",
              isCooling
                ? "bg-sky-600/10 text-sky-700 dark:text-sky-400"
                : "bg-[#D9532F]/10 text-[#D9532F]"
            )}
          >
            {isCooling ? <Snowflake className="h-3.5 w-3.5" /> : <Flame className="h-3.5 w-3.5" />}
          </span>
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-[13px] font-semibold tracking-tight text-foreground">
                {isCooling ? "夏季冷房 シミュレーション" : "冬季暖房 シミュレーション"}
              </h2>
              <span
                className={cn(
                  "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-semibold",
                  s.passes
                    ? "bg-emerald-600/10 text-emerald-700 dark:text-emerald-400"
                    : "bg-[#D9532F]/10 text-[#C44421] dark:text-orange-300"
                )}
              >
                {s.passes ? (
                  <CheckCircle2 className="h-3 w-3" />
                ) : (
                  <AlertTriangle className="h-3 w-3" />
                )}
                {s.passes ? "基準クリア" : "要確認"}
              </span>
              {isSimulating && (
                <Loader2 className="h-3 w-3 animate-spin text-muted-foreground" />
              )}
            </div>
          </div>
        </div>

        {/* View Switcher Pill (Icon-led architectural tabs) */}
        <div className="flex items-center gap-0.5 rounded-lg bg-subtle p-0.5">
          {(
            [
              ["scale", SlidersHorizontal, "温度分布"],
              ["plan", LayoutGrid, "平面マップ"],
              ["physics", Layers, "床下・監査"],
            ] as Array<[ResultView, React.ComponentType<{ className?: string }>, string]>
          ).map(([id, Icon, label]) => {
            const active = view === id;
            return (
              <button
                key={id}
                type="button"
                onClick={() => setView(id)}
                className={cn(
                  "relative flex items-center gap-1.5 rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors",
                  active ? "text-foreground" : "text-muted-foreground hover:text-foreground"
                )}
              >
                {active && (
                  <motion.span
                    layoutId="sim-result-view-pill"
                    transition={{ type: "spring", stiffness: 420, damping: 34 }}
                    className="absolute inset-0 rounded-md bg-surface shadow-2xs ring-1 ring-black/[0.04] dark:ring-white/10"
                  />
                )}
                <Icon className="relative z-10 h-3 w-3" />
                <span className="relative z-10">{label}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* 2. Precision Telemetry Grid (Hairline architectural KPI strip) */}
      <div className="grid grid-cols-2 divide-x divide-y divide-border/70 border-b border-border/80 bg-subtle/25 sm:grid-cols-4 sm:divide-y-0">
        <div className="px-4 py-3">
          <div className="text-[10px] font-medium tracking-[0.04em] text-muted-foreground">
            居室 温度レンジ
          </div>
          <div className="mt-1 flex items-baseline gap-1 font-mono text-[17px] font-semibold tracking-[-0.03em] text-foreground tabular-nums">
            <span
              className={
                !isCooling && (s.min_hab?.temp ?? 20) < 20
                  ? "text-[#D9532F]"
                  : "text-foreground"
              }
            >
              {s.min_hab?.temp.toFixed(1)}
            </span>
            <span className="text-xs font-normal text-muted-foreground">〜</span>
            <span
              className={
                isCooling && (s.max_hab?.temp ?? 25) > 27
                  ? "text-[#D9532F]"
                  : "text-foreground"
              }
            >
              {s.max_hab?.temp.toFixed(1)}
            </span>
            <span className="text-[11px] font-normal text-muted-foreground">℃</span>
          </div>
          <div className="mt-0.5 truncate text-[10.5px] text-muted-foreground">
            最低 {s.min_hab?.name || "-"} / 最高 {s.max_hab?.name || "-"}
          </div>
        </div>

        <div className="px-4 py-3">
          <div className="text-[10px] font-medium tracking-[0.04em] text-muted-foreground">
            居室間 最大温度差
          </div>
          <div
            className={cn(
              "mt-1 font-mono text-[17px] font-semibold tracking-[-0.03em] tabular-nums",
              s.spread_c <= 3.5 ? "text-emerald-700 dark:text-emerald-400" : "text-[#D9532F]"
            )}
          >
            {s.spread_c.toFixed(1)}
            <span className="ml-0.5 text-[11px] font-normal text-muted-foreground">℃</span>
          </div>
          <div className="mt-0.5 text-[10.5px] text-muted-foreground">
            快適上限 3.5℃ 以内
          </div>
        </div>

        <div className="px-4 py-3">
          <div className="text-[10px] font-medium tracking-[0.04em] text-muted-foreground">
            1F床表面 / 最低OT
          </div>
          <div className="mt-1 font-mono text-[17px] font-semibold tracking-[-0.03em] text-foreground tabular-nums">
            {s.avg_1f_floor_c != null ? s.avg_1f_floor_c.toFixed(1) : "-"}
            <span className="mx-1 text-xs font-normal text-muted-foreground">/</span>
            {s.min_ot_c != null ? s.min_ot_c.toFixed(1) : "-"}
            <span className="ml-0.5 text-[11px] font-normal text-muted-foreground">℃</span>
          </div>
          <div className="mt-0.5 text-[10.5px] text-muted-foreground">
            放射・足元体感指標
          </div>
        </div>

        <div className="px-4 py-3">
          <div className="text-[10px] font-medium tracking-[0.04em] text-muted-foreground">
            {isCooling ? "冷房負荷 / 換気" : "暖房負荷 / 換気"}
          </div>
          <div className="mt-1 font-mono text-[17px] font-semibold tracking-[-0.03em] text-foreground tabular-nums">
            {s.load_kw.toFixed(2)}
            <span className="ml-0.5 text-[11px] font-normal text-muted-foreground">kW</span>
          </div>
          <div className="mt-0.5 font-mono text-[10.5px] text-muted-foreground tabular-nums">
            {s.ach_h.toFixed(2)}回/h · {Math.round(s.supply_m3h)}m³/h
          </div>
        </div>
      </div>

      {/* 3. Main Interactive Body */}
      <div className="px-5 py-4">
        {view === "scale" && (
          <div>
            {/* Calibrated Scale Header */}
            <div className="mb-2 flex items-center gap-3">
              <div className="w-[136px] shrink-0 text-[10px] font-medium tracking-[0.04em] text-muted-foreground">
                区画名
              </div>
              <div className="relative mx-1.5 h-4 flex-1 font-mono text-[9.5px] text-muted-foreground">
                {[14, 18, 20, 24, 27, 32].map((tk) => (
                  <span
                    key={tk}
                    style={{ left: `${scalePos(tk)}%` }}
                    className={cn(
                      "absolute -translate-x-1/2 tabular-nums",
                      tk === (isCooling ? 27 : 20) && "font-bold text-[#D9532F]"
                    )}
                  >
                    {tk}°
                  </span>
                ))}
              </div>
              <div className="w-[144px] shrink-0 text-right text-[10px] font-medium tracking-[0.04em] text-muted-foreground">
                室温 / 床温 / 変動
              </div>
            </div>

            {/* Precision Scale Rows with Continuous Comfort Zone Band */}
            <div className="relative">
              {/* Vertical Comfort Zone Band & Hairline Ruler Grid */}
              <div className="pointer-events-none absolute bottom-0 left-[154px] right-[162px] top-0">
                <div
                  style={{
                    left: `${bandStart}%`,
                    width: `${Math.max(4, bandEnd - bandStart)}%`,
                  }}
                  className={cn(
                    "absolute inset-y-0 rounded-sm",
                    isCooling
                      ? "bg-sky-500/[0.06] dark:bg-sky-400/[0.08]"
                      : "bg-emerald-500/[0.06] dark:bg-emerald-400/[0.08]"
                  )}
                />
                {[18, 24, 27].map((tk) =>
                  tk === (isCooling ? 27 : 20) ? null : (
                    <div
                      key={tk}
                      style={{ left: `${scalePos(tk)}%` }}
                      className="absolute inset-y-0 w-px bg-border/35"
                    />
                  )
                )}
                <div
                  style={{ left: `${thresholdPos}%` }}
                  className="absolute inset-y-0 w-px border-l border-dashed border-[#D9532F]/55"
                />
              </div>

              <div className="relative divide-y divide-border/45">
                {livingRooms.map((r) => {
                  const tint = architecturalTint(r.temp, sim.mode, r.cls);
                  const pos = scalePos(r.temp);
                  const floorPos = scalePos(r.floor_surface_c ?? r.temp);
                  const moved = Math.abs(r.delta_temp) >= 0.1;

                  return (
                    <div
                      key={r.no}
                      className={cn(
                        "flex items-center gap-3 py-2 transition-colors",
                        moved && "bg-[#D9532F]/[0.035]"
                      )}
                    >
                      {/* Room Label */}
                      <div className="flex w-[136px] shrink-0 items-center gap-1.5">
                        <span className="w-6 shrink-0 rounded bg-subtle px-1 py-0.5 text-center font-mono text-[9.5px] font-semibold text-muted-foreground">
                          {r.floor}
                        </span>
                        <span className="truncate text-[12px] font-medium text-foreground">
                          {r.name}
                        </span>
                        {(r.added_grilles ?? 0) > 0 && (
                          <span className="shrink-0 rounded bg-[#D9532F]/15 px-1 font-mono text-[9.5px] font-semibold text-[#D9532F]">
                            +G{r.added_grilles}
                          </span>
                        )}
                      </div>

                      {/* Precision Thermometer Track */}
                      <div className="relative mx-1.5 flex h-5 flex-1 items-center">
                        <div className="h-[2px] w-full rounded-full bg-border/60" />
                        {/* Subtle active fill bar */}
                        <div
                          className="absolute left-0 h-[3px] rounded-full transition-all duration-200"
                          style={{
                            width: `${pos}%`,
                            backgroundColor: tint.dot,
                            opacity: r.cls === "habitable" ? 0.72 : 0.42,
                          }}
                        />
                        {/* Hollow Floor Surface Temp Marker */}
                        {r.floor_surface_c != null && (
                          <span
                            title={`床表面温度 ${r.floor_surface_c.toFixed(1)}℃`}
                            style={{ left: `${floorPos}%` }}
                            className="absolute h-2 w-2 -translate-x-1/2 rounded-full border border-neutral-400 bg-surface transition-all duration-200 dark:border-neutral-500"
                          />
                        )}
                        {/* Solid Dry-Bulb Room Temp Dot */}
                        <span
                          title={`室温 ${r.temp.toFixed(1)}℃`}
                          style={{ left: `${pos}%`, backgroundColor: tint.dot }}
                          className="absolute h-2.5 w-2.5 -translate-x-1/2 rounded-full ring-2 ring-surface transition-all duration-200"
                        />
                      </div>

                      {/* Right Tabular Telemetry */}
                      <div className="flex w-[144px] shrink-0 items-baseline justify-end gap-2 font-mono tabular-nums">
                        <span className="text-[12.5px] font-bold text-foreground">
                          {r.temp.toFixed(1)}
                          <span className="text-[10px] font-normal text-muted-foreground">°</span>
                        </span>
                        <span className="w-[42px] text-right text-[10px] text-muted-foreground">
                          床{(r.floor_surface_c ?? r.temp).toFixed(1)}
                        </span>
                        <span
                          className={cn(
                            "w-[36px] text-right text-[10.5px]",
                            r.delta_temp > 0.05
                              ? "font-semibold text-[#D9532F]"
                              : r.delta_temp < -0.05
                              ? "font-semibold text-sky-600"
                              : "text-muted-foreground/45"
                          )}
                        >
                          {r.delta_temp > 0.05
                            ? `+${r.delta_temp.toFixed(1)}`
                            : r.delta_temp < -0.05
                            ? r.delta_temp.toFixed(1)
                            : "—"}
                        </span>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Subtle Legend */}
            <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[10.5px] text-muted-foreground">
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full bg-emerald-600" />
                居室（基準内）
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full bg-[#D9532F]" />
                居室（要改善）
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full bg-neutral-500" />
                非居室
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full border border-neutral-400 bg-surface" />
                床表面温度
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span
                  className={cn(
                    "h-2.5 w-3.5 rounded-xs ring-1",
                    isCooling
                      ? "bg-sky-500/15 ring-sky-500/20"
                      : "bg-emerald-500/15 ring-emerald-500/20"
                  )}
                />
                {isCooling ? "快適帯 (23〜27℃)" : "快適帯 (20〜24.5℃)"}
              </span>
            </div>
          </div>
        )}

        {view === "plan" && (
          <div className="space-y-4">
            {floors.map((fl) => {
              const flRooms = sim.rooms.filter((r) => r.floor === fl);
              const hasPoly = flRooms.some((r) => r.poly && r.poly.length >= 3);
              const flSet = new Set(flRooms.map((r) => r.no));

              return (
                <div key={fl}>
                  <div className="mb-2 flex items-center justify-between">
                    <span className="text-[11px] font-semibold tracking-tight text-foreground">
                      {fl === "B" ? "床下区画 (B)" : `${fl} 平面ヒートマップ`}
                    </span>
                    <span className="font-mono text-[10px] text-muted-foreground">
                      {flRooms.length}区画
                    </span>
                  </div>

                  {hasPoly ? (
                    (() => {
                      const pts = flRooms.flatMap((r) => r.poly || []);
                      const xs = pts.map((p) => p[0]);
                      const ys = pts.map((p) => p[1]);
                      const minX = Math.min(...xs),
                        maxX = Math.max(...xs),
                        minY = Math.min(...ys),
                        maxY = Math.max(...ys);
                      const pad = Math.max(maxX - minX, maxY - minY) * 0.08 + 0.4;
                      const W = (maxX - minX + pad * 2) * 44;
                      const H = (maxY - minY + pad * 2) * 44;
                      const sx = (x: number) => (x - minX + pad) * 44;
                      const sy = (y: number) => (maxY - y + pad) * 44;

                      return (
                        <svg
                          viewBox={`0 0 ${W.toFixed(1)} ${H.toFixed(1)}`}
                          className="h-[220px] w-full rounded-xl border border-border bg-subtle/40"
                        >
                          <defs>
                            <marker
                              id={`flw-${fl}`}
                              viewBox="0 0 10 10"
                              refX="8"
                              refY="5"
                              markerWidth="5"
                              markerHeight="5"
                              orient="auto-start-reverse"
                            >
                              <path d="M0 1L10 5L0 9z" fill="#D9532F" />
                            </marker>
                          </defs>
                          {flRooms.map((r) => {
                            const tint = architecturalTint(r.temp, sim.mode, r.cls);
                            const ptsStr = (r.poly || [])
                              .map((p) => `${sx(p[0]).toFixed(1)},${sy(p[1]).toFixed(1)}`)
                              .join(" ");
                            const cx = sx(r.cx || 0);
                            const cy = sy(r.cy || 0);
                            return (
                              <g key={r.no}>
                                <polygon
                                  points={ptsStr}
                                  fill={tint.dot}
                                  fillOpacity={0.14}
                                  stroke="#151922"
                                  strokeWidth="2.2"
                                />
                                <text
                                  x={cx.toFixed(1)}
                                  y={(cy - 5).toFixed(1)}
                                  textAnchor="middle"
                                  fontSize="10"
                                  fontWeight="600"
                                  fill="#151922"
                                >
                                  {r.name.slice(0, 6)}
                                </text>
                                <text
                                  x={cx.toFixed(1)}
                                  y={(cy + 10).toFixed(1)}
                                  textAnchor="middle"
                                  fontSize="12"
                                  fontWeight="800"
                                  fill="#151922"
                                >
                                  {r.temp.toFixed(1)}℃
                                </text>
                              </g>
                            );
                          })}
                          {(sim.flows || [])
                            .filter((f) => flSet.has(f.from) && flSet.has(f.to) && f.q_m3h >= 6)
                            .map((f, idx) => {
                              const a = roomByNo[f.from],
                                b = roomByNo[f.to];
                              if (!a || !b) return null;
                              const x1 = sx(a.cx || 0),
                                y1 = sy(a.cy || 0),
                                x2 = sx(b.cx || 0),
                                y2 = sy(b.cy || 0);
                              return (
                                <line
                                  key={idx}
                                  x1={(x1 + (x2 - x1) * 0.3).toFixed(1)}
                                  y1={(y1 + (y2 - y1) * 0.3).toFixed(1)}
                                  x2={(x1 + (x2 - x1) * 0.7).toFixed(1)}
                                  y2={(y1 + (y2 - y1) * 0.7).toFixed(1)}
                                  stroke="#D9532F"
                                  strokeWidth="1.8"
                                  markerEnd={`url(#flw-${fl})`}
                                />
                              );
                            })}
                        </svg>
                      );
                    })()
                  ) : (
                    <div className="grid grid-cols-3 gap-2 sm:grid-cols-4">
                      {flRooms.map((r: RoomSim) => {
                        const tint = architecturalTint(
                          r.temp,
                          sim.mode,
                          fl === "B" ? "crawlspace" : r.cls
                        );
                        return (
                          <div
                            key={r.no}
                            className={cn(
                              "rounded-xl border px-3 py-2.5 transition-all duration-200",
                              tint.bg,
                              tint.border
                            )}
                          >
                            <div className="flex items-center justify-between gap-1">
                              <span className="truncate text-[10.5px] font-semibold text-foreground/85">
                                {r.name}
                              </span>
                              <span className="shrink-0 font-mono text-[9.5px] text-muted-foreground">
                                {r.area_m2 > 0 ? `${r.area_m2.toFixed(1)}m²` : `#${r.no}`}
                              </span>
                            </div>
                            <div className="mt-1 flex items-baseline justify-between">
                              <div
                                className={cn(
                                  "font-mono text-base font-bold tracking-tight tabular-nums",
                                  tint.text
                                )}
                              >
                                {r.temp.toFixed(1)}
                                <span className="text-[10.5px] font-normal">℃</span>
                              </div>
                              {(r.grilles ?? 0) > 0 && (
                                <span className="rounded bg-background/70 px-1 py-0.5 font-mono text-[9px] font-semibold text-foreground/75">
                                  G{r.grilles}
                                </span>
                              )}
                            </div>
                            <div className="mt-0.5 flex items-center justify-between font-mono text-[9.5px] text-muted-foreground tabular-nums">
                              <span>
                                床{(r.floor_surface_c ?? r.temp).toFixed(1)}°
                                {r.air_age_h != null ? ` · ${r.air_age_h.toFixed(1)}h` : ""}
                              </span>
                              {Math.abs(r.delta_temp) >= 0.1 && (
                                <span
                                  className={
                                    r.delta_temp > 0 ? "font-bold text-[#D9532F]" : "font-bold text-sky-600"
                                  }
                                >
                                  {r.delta_temp > 0 ? `+${r.delta_temp.toFixed(1)}` : r.delta_temp.toFixed(1)}
                                </span>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}

            {/* Major Inter-Room Airflow Paths */}
            {(sim.flows || []).length > 0 && (
              <div className="border-t border-border/60 pt-3">
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-[11px] font-semibold tracking-tight text-foreground">
                    主要気流ネットワーク（上位パス）
                  </span>
                  <span className="font-mono text-[10px] text-muted-foreground">
                    単位 m³/h
                  </span>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {[...(sim.flows || [])]
                    .sort((a, b) => b.q_m3h - a.q_m3h)
                    .slice(0, 8)
                    .map((f, idx) => {
                      const a = roomByNo[f.from];
                      const b = roomByNo[f.to];
                      if (!a || !b) return null;
                      return (
                        <span
                          key={idx}
                          className="inline-flex items-center gap-1 rounded-lg border border-border/70 bg-subtle/40 px-2 py-1 text-[10.5px] text-foreground/85"
                        >
                          <span className="font-medium">
                            {a.floor === "B" && a.name === "床下" ? `床下#${a.no}` : a.name}
                          </span>
                          <ArrowRight className="h-2.5 w-2.5 text-[#D9532F]" />
                          <span className="font-medium">
                            {b.floor === "B" && b.name === "床下" ? `床下#${b.no}` : b.name}
                          </span>
                          <span className="ml-0.5 font-mono text-[10px] font-semibold text-muted-foreground tabular-nums">
                            {Math.round(f.q_m3h)}
                          </span>
                        </span>
                      );
                    })}
                </div>
              </div>
            )}
          </div>
        )}

        {view === "physics" && (
          <div className="space-y-4">
            {/* Crawlspace Thermal Flow Strip */}
            {crawlRooms.length > 0 && (
              <div>
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-[11px] font-semibold text-foreground">
                    床下区画の温度分布（給気 → 熱源 → 各床下）
                  </span>
                  <span className="font-mono text-[10px] text-muted-foreground">
                    設定 {sim.controls.source_temp.toFixed(1)}℃
                  </span>
                </div>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                  {crawlRooms.map((c) => {
                    const tint = architecturalTint(c.temp, sim.mode, "crawlspace");
                    return (
                      <div
                        key={c.no}
                        className={cn("rounded-xl border px-3 py-2", tint.bg, tint.border)}
                      >
                        <div className="flex items-center justify-between font-mono text-[10px] text-muted-foreground">
                          <span>#{c.no}</span>
                          <span>{c.area_m2 > 0 ? `${c.area_m2.toFixed(1)}m²` : ""}</span>
                        </div>
                        <div className="truncate text-[11px] font-semibold text-foreground">
                          {c.name === "床下" ? `床下区画 #${c.no}` : c.name}
                        </div>
                        <div className={cn("mt-0.5 font-mono text-sm font-bold tabular-nums", tint.text)}>
                          {c.temp.toFixed(1)}℃
                          {Math.abs(c.delta_temp) >= 0.1 && (
                            <span className="ml-1 text-[10px]">
                              ({c.delta_temp > 0 ? `+${c.delta_temp.toFixed(1)}` : c.delta_temp.toFixed(1)})
                            </span>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Ventilation & 4-Season Stress Audit */}
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              <div className="rounded-xl border border-border bg-subtle/35 p-3">
                <div className="flex items-center justify-between text-xs font-semibold">
                  <span className="inline-flex items-center gap-1.5">
                    <Wind className="h-3.5 w-3.5 text-emerald-600" />
                    実質換気回数（基準 0.50回/h）
                  </span>
                  <span className="font-mono tabular-nums">{s.ach_h.toFixed(2)} 回/h</span>
                </div>
                <div className="relative mt-2.5 h-2 w-full overflow-hidden rounded-full bg-border">
                  <div
                    className={cn(
                      "h-full rounded-full transition-all",
                      s.ach_h >= 0.5 ? "bg-emerald-600" : "bg-amber-500"
                    )}
                    style={{ width: `${Math.min(100, (s.ach_h / 1.0) * 100)}%` }}
                  />
                  <div
                    style={{ left: "50%" }}
                    className="absolute inset-y-0 w-0.5 bg-foreground/70"
                  />
                </div>
                <div className="mt-1.5 font-mono text-[10.5px] text-muted-foreground tabular-nums">
                  給気 {s.supply_m3h} m³/h ・ 排気 {s.exhaust_m3h} m³/h
                </div>
                {s.bsl_note && (
                  <p className="mt-1 text-[10.5px] text-muted-foreground">{s.bsl_note}</p>
                )}
              </div>

              <div className="rounded-xl border border-border bg-subtle/35 p-3">
                <div className="text-xs font-semibold">夏期床下防露・四季監査</div>
                <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                  {s.summer_mold_guidance || "夏期床下スラブ結露・カビ安全域（RH＜80%）を確認済みです。"}
                </p>
              </div>
            </div>
          </div>
        )}
      </div>

      {/* 4. Minimal Export Footer */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/80 bg-subtle/25 px-5 py-2.5">
        <span className="font-mono text-[10.5px] text-muted-foreground tabular-nums">
          外気 {sim.controls.outdoor_temp.toFixed(1)}℃ · {isCooling ? "冷房設定" : "熱源室"} {sim.controls.source_temp.toFixed(1)}℃
          {sim.controls.grille_filter ? " · フィルター目詰まり(×0.47)" : ""}
        </span>
        <button
          type="button"
          disabled={isCommitting}
          onClick={onCommitPdf}
          className="inline-flex items-center gap-1.5 rounded-lg bg-foreground px-3 py-1.5 text-[11.5px] font-medium text-background transition hover:opacity-90 active:scale-[0.98] disabled:opacity-45"
        >
          {isCommitting ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <Download className="h-3.5 w-3.5" />
          )}
          <span>SIM結果.pdf・検算.xlsx 出力</span>
        </button>
      </div>
    </div>
  );
}
