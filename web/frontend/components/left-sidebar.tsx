"use client";

import React from "react";
import { Plus, Puzzle, Settings, Trash2 } from "lucide-react";
import { Skeleton, SkeletonReveal } from "@/components/ui/skeleton";
import type { SessionListItem } from "@/lib/types";

interface LeftSidebarProps {
  loading: boolean;
  sessions: SessionListItem[];
  activeId: string | null;
  onNewSession: () => void;
  onOpenPlugins: () => void;
  onOpenSettings: () => void;
  onSelectSession: (id: string) => void;
  onDeleteSession: (id: string, e: React.MouseEvent) => void;
}

export function LeftSidebar({
  loading,
  sessions,
  activeId,
  onNewSession,
  onOpenPlugins,
  onOpenSettings,
  onSelectSession,
  onDeleteSession,
}: LeftSidebarProps) {
  return (
    <aside className="flex h-full w-[236px] shrink-0 flex-col border-r border-border/80 bg-surface">
      {/* Top actions: + 新規セッション & プラグイン */}
      <div className="space-y-1 p-3">
        <button
          type="button"
          onClick={onNewSession}
          className="flex w-full items-center gap-2 rounded-xl border border-border bg-background/80 px-3 py-2 text-xs font-semibold text-foreground shadow-[0_1px_1px_rgba(0,0,0,0.02)] transition-all hover:border-foreground/25 hover:bg-subtle active:scale-[0.99]"
        >
          <Plus className="h-3.5 w-3.5 text-[#D9532F]" />
          <span>新規セッション</span>
        </button>

        <button
          type="button"
          onClick={onOpenPlugins}
          className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-xs font-medium text-muted-foreground transition-colors hover:bg-subtle hover:text-foreground"
        >
          <Puzzle className="h-3.5 w-3.5" />
          <span>プラグイン</span>
        </button>
      </div>

      <div className="mx-3 border-t border-border/80" />

      {/* Middle: 物件名 + インデント1行要約 */}
      <nav className="flex-1 overflow-y-auto px-2 py-3">
        <SkeletonReveal
          loading={loading}
          skeleton={
            <div className="space-y-3.5 px-2 py-1">
              {[0, 1, 2].map((i) => (
                <div key={i} className="space-y-1.5">
                  <Skeleton className="h-3.5 w-24" />
                  <Skeleton className="ml-3 h-2.5 w-36" />
                </div>
              ))}
            </div>
          }
        >
          <div className="space-y-1">
            {sessions.map((s) => {
              const active = s.id === activeId;
              const isWarn = s.summary_line.includes("要確認");
              return (
                <div
                  key={s.id}
                  onClick={() => onSelectSession(s.id)}
                  className={`group relative cursor-pointer rounded-xl px-3 py-2.5 transition-all ${
                    active
                      ? "bg-subtle text-foreground"
                      : "text-foreground/80 hover:bg-subtle/60 hover:text-foreground"
                  }`}
                >
                  <div className="flex items-center justify-between gap-1.5">
                    <div className="flex min-w-0 items-center gap-2">
                      <span
                        className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                          isWarn ? "bg-[#D9532F]" : "bg-emerald-600"
                        }`}
                      />
                      <span className="truncate text-[12.5px] font-semibold tracking-tight">
                        {s.house_name}
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={(e) => onDeleteSession(s.id, e)}
                      title="削除"
                      className="hidden rounded p-0.5 text-muted-foreground hover:text-red-500 group-hover:block"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </div>
                  <div className="mt-0.5 truncate pl-3.5 font-mono text-[10.5px] text-muted-foreground tabular-nums">
                    {s.summary_line || "待機中"}
                  </div>
                </div>
              );
            })}
          </div>
        </SkeletonReveal>
      </nav>

      {/* Bottom-left: 設定 */}
      <div className="border-t border-border/80 p-3">
        <button
          type="button"
          onClick={onOpenSettings}
          className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-xs font-medium text-muted-foreground transition-colors hover:bg-subtle hover:text-foreground"
        >
          <Settings className="h-3.5 w-3.5" />
          <span>設定</span>
        </button>
      </div>
    </aside>
  );
}
