"use client";

import React from "react";
import { useTheme } from "next-themes";
import { CheckCircle2, Moon, Puzzle, Settings, Sun, X } from "lucide-react";
import type { AppSettings, Lang, PluginItem } from "@/lib/types";

export function PluginsModal({
  open,
  lang,
  plugins,
  onClose,
}: {
  open: boolean;
  lang: Lang;
  plugins: PluginItem[];
  onClose: () => void;
}) {
  if (!open) return null;
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
      onClick={onClose}
    >
      <div
        className="w-full max-w-md rounded-2xl border border-border bg-surface p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <div className="flex items-center gap-2 text-sm font-bold">
            <Puzzle className="h-4 w-4 text-accent" />
            <span>接続済み BAQOOL プラグイン</span>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1 text-muted hover:bg-subtle hover:text-foreground"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="space-y-2">
          {plugins.map((p) => (
            <div
              key={p.id}
              className="flex items-start justify-between gap-3 rounded-xl border border-border bg-background/60 p-3"
            >
              <div>
                <div className="text-xs font-semibold">{p.name}</div>
                <div className="mt-0.5 text-[11px] text-muted">{p.desc}</div>
              </div>
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-500" />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

export function SettingsModal({
  open,
  settings,
  onSave,
  onClose,
}: {
  open: boolean;
  settings: AppSettings;
  onSave: (patch: Partial<AppSettings>) => void;
  onClose: () => void;
}) {
  const { theme, setTheme } = useTheme();
  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
      onClick={onClose}
    >
      <div
        className="w-full max-w-sm rounded-2xl border border-border bg-surface p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <div className="flex items-center gap-2 text-sm font-bold">
            <Settings className="h-4 w-4 text-accent" />
            <span>設定</span>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1 text-muted hover:bg-subtle hover:text-foreground"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="space-y-4 text-xs">
          <div>
            <div className="mb-1.5 font-semibold text-muted">テーマ</div>
            <div className="grid grid-cols-2 gap-1.5">
              <button
                type="button"
                onClick={() => setTheme("light")}
                className={`flex items-center justify-center gap-1.5 rounded-lg border py-2 font-semibold ${
                  theme !== "dark"
                    ? "border-foreground bg-foreground text-background"
                    : "border-border bg-background hover:bg-subtle"
                }`}
              >
                <Sun className="h-3.5 w-3.5" />
                ライト
              </button>
              <button
                type="button"
                onClick={() => setTheme("dark")}
                className={`flex items-center justify-center gap-1.5 rounded-lg border py-2 font-semibold ${
                  theme === "dark"
                    ? "border-foreground bg-foreground text-background"
                    : "border-border bg-background hover:bg-subtle"
                }`}
              >
                <Moon className="h-3.5 w-3.5" />
                ダーク
              </button>
            </div>
          </div>

          <div>
            <div className="mb-1.5 font-semibold text-muted">デフォルト地域</div>
            <select
              value={settings.default_city}
              onChange={(e) => onSave({ default_city: e.target.value })}
              className="h-9 w-full rounded-lg border border-border bg-background px-2.5 text-xs outline-none"
            >
              {["札幌", "旭川", "釧路", "函館", "仙台", "東京", "大阪"].map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </div>
        </div>
      </div>
    </div>
  );
}
