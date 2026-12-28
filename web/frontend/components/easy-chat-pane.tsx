"use client";

/**
 * Center Chat Pane powered by official Surajmaurya1/easyui components:
 *  - AIAgentActivity (icon-only fully collapsible progress bar, zero ms counters)
 *  - RealtimeSimCard (obsessively crafted architectural thermal instrument)
 *  - PromptInput (accepts .png, .jpeg, .jpg, .pdf, .jww, .jwc)
 *  - Skeleton / SkeletonReveal / SkeletonAvatar / SkeletonText
 */
import React, { useEffect, useMemo, useRef } from "react";
import { Download, FileText, Flame, Snowflake } from "lucide-react";
import { AIAgentActivity, type AgentActivityItemData } from "@/components/ui/ai-agent-activity";
import { PromptInput, type PromptModel, type PromptSubmit } from "@/components/ui/prompt-input";
import {
  Skeleton,
  SkeletonAvatar,
  SkeletonReveal,
  SkeletonText,
} from "@/components/ui/skeleton";
import { RealtimeSimCard } from "@/components/realtime-sim-card";
import type { ChatMessage, SimState } from "@/lib/types";

const ACCEPTED_FILES = ".png,.jpeg,.jpg,.pdf,.jww,.jwc";

const BAQOOL_MODELS: PromptModel[] = [
  { id: "baqool-v2", name: "BAQOOL v2 連成", description: "標準パッシブ換気・温熱連成エンジン", badge: "標準" },
  { id: "strict-25", name: "25室原票厳密", description: "社内原票・Rule 2-1-3/2-1-4 厳格検証", badge: "厳密" },
  { id: "fast-preview", name: "高速プレビュー", description: "初期プラン検討用の即時概算モード", badge: "高速" },
];

interface EasyChatPaneProps {
  sessionId: string | null;
  houseName: string;
  loadingSession: boolean;
  messages: ChatMessage[];
  sim: SimState | null;
  isSimulating: boolean;
  isSending: boolean;
  isCommitting: boolean;
  onSend: (text: string, files: File[]) => Promise<void>;
  onCommitPdf: () => Promise<void>;
}

function renderSimpleMarkdown(text: string) {
  return text.split("\n").map((line, i) => {
    const trimmed = line.trim();
    if (!trimmed) return <div key={i} className="h-1.5" />;
    const isBullet = trimmed.startsWith("- ");
    const body = isBullet ? trimmed.slice(2) : line;
    const parts = body.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).map((tok, j) => {
      if (tok.startsWith("**") && tok.endsWith("**")) {
        return (
          <strong key={j} className="font-semibold text-foreground">
            {tok.slice(2, -2)}
          </strong>
        );
      }
      if (tok.startsWith("`") && tok.endsWith("`")) {
        return (
          <code
            key={j}
            className="rounded border border-border bg-subtle px-1 py-0.5 font-mono text-[11px]"
          >
            {tok.slice(1, -1)}
          </code>
        );
      }
      return <React.Fragment key={j}>{tok}</React.Fragment>;
    });
    if (isBullet) {
      return (
        <div key={i} className="flex items-start gap-2 text-[13.5px] leading-relaxed">
          <span className="mt-2 h-1 w-1 shrink-0 rounded-full bg-muted" />
          <span>{parts}</span>
        </div>
      );
    }
    return (
      <p key={i} className="text-[13.5px] leading-relaxed">
        {parts}
      </p>
    );
  });
}

export function EasyChatPane({
  sessionId,
  houseName,
  loadingSession,
  messages,
  sim,
  isSimulating,
  isSending,
  isCommitting,
  onSend,
  onCommitPdf,
}: EasyChatPaneProps) {
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (messages.length > 1) {
      endRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages.length]);

  const isCooling = sim?.mode === "cooling";
  const isBusy = isSending || isSimulating || isCommitting;

  const activities: AgentActivityItemData[] = useMemo(() => {
    if (isSending) {
      return [
        {
          id: "live-1",
          type: "reading",
          title: "添付図面・指示内容の解析",
          description: "原本保護領域へ保存し、柱芯・部屋区画・指示条件を解析しています...",
          status: "running",
        },
        {
          id: "live-2",
          type: "searching",
          title: "公的サッシ個別U値カタログ照合（Rule 2-1-3）",
          status: "pending",
        },
        {
          id: "live-3",
          type: "code_execution",
          title: "BAQOOL 連成熱・気流ソルバー実行",
          status: "pending",
        },
        {
          id: "live-4",
          type: "thinking",
          title: "人通口・床ガラリ推奨アラート生成",
          status: "pending",
        },
      ];
    }
    if (isCommitting && sim?.activities) {
      return [
        ...sim.activities,
        {
          id: "live-commit",
          type: "writing",
          title: "SIM結果.pdf・検算.xlsx の生成中...",
          description: "確定条件で最終納品図と検算原票を書き出しています。",
          status: "running",
        },
      ];
    }
    if (isSimulating && sim?.activities) {
      return sim.activities.map((a) =>
        a.id === "act-solve"
          ? { ...a, status: "running", description: "温度条件変更をリアルタイム再計算中..." }
          : a
      );
    }
    return sim?.activities || [];
  }, [isSending, isCommitting, isSimulating, sim]);

  const handlePromptSend = async (payload: PromptSubmit) => {
    await onSend(payload.text, payload.files);
  };

  return (
    <main className="relative flex min-w-0 flex-1 flex-col overflow-hidden bg-background">
      {/* Ultra-Clean Studio Header — NO LIVE ms badges */}
      <header className="flex h-12 shrink-0 items-center justify-between border-b border-border/80 bg-surface/85 px-6 backdrop-blur">
        {loadingSession ? (
          <div className="flex items-center gap-2.5">
            <Skeleton className="h-4 w-24" />
            <Skeleton className="h-5 w-14 rounded-full" />
          </div>
        ) : (
          <div className="flex items-center gap-2.5">
            <span className="text-[14px] font-semibold tracking-tight text-foreground">
              {houseName || "BAQOOL SIM"}
            </span>
            {sim && (
              <span
                className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                  isCooling
                    ? "bg-sky-600/10 text-sky-700 dark:text-sky-400"
                    : "bg-[#D9532F]/10 text-[#C44421] dark:text-orange-300"
                }`}
              >
                {isCooling ? <Snowflake className="h-3 w-3" /> : <Flame className="h-3 w-3" />}
                {isCooling ? "冷房" : "暖房"}
              </span>
            )}
          </div>
        )}
        <div />
      </header>

      {/* Main Scrollable Stream */}
      <div className="flex-1 overflow-y-auto px-5 py-6">
        <div className="mx-auto w-full max-w-[740px]">
          <SkeletonReveal
            loading={loadingSession}
            skeleton={
              <div className="space-y-5">
                <div className="flex items-start gap-3.5">
                  <SkeletonAvatar size={28} />
                  <div className="flex-1 space-y-2 pt-1">
                    <Skeleton className="h-3.5 w-24" />
                    <SkeletonText lines={2} />
                  </div>
                </div>
                <Skeleton className="h-10 w-full rounded-xl" />
                <div className="space-y-4 rounded-2xl border border-border bg-surface p-5">
                  <div className="grid grid-cols-4 gap-3">
                    {[0, 1, 2, 3].map((i) => (
                      <Skeleton key={i} className="h-14 rounded-lg" />
                    ))}
                  </div>
                  <div className="space-y-2.5 pt-2">
                    {[0, 1, 2, 3, 4, 5].map((i) => (
                      <Skeleton key={i} className="h-4 w-full" />
                    ))}
                  </div>
                </div>
              </div>
            }
          >
            <div className="flex flex-col gap-5">
              {/* Chat Messages */}
              {messages.map((m) => (
                <div key={m.id} className="flex items-start gap-3.5">
                  <div
                    className={`mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full border text-[11px] font-bold ${
                      m.role === "user"
                        ? "border-border bg-subtle text-foreground"
                        : "border-foreground bg-foreground text-background"
                    }`}
                  >
                    {m.role === "user" ? "U" : "B"}
                  </div>

                  <div className="min-w-0 flex-1 space-y-2">
                    <div className="flex items-center gap-2">
                      <span className="text-xs font-semibold">
                        {m.role === "user" ? "あなた" : "BAQOOL"}
                      </span>
                      {m.ts && <span className="font-mono text-[10px] text-muted">{m.ts}</span>}
                    </div>

                    <div className="space-y-1 text-foreground/90">
                      {renderSimpleMarkdown(m.content)}
                    </div>

                    {m.attachments && m.attachments.length > 0 && (
                      <div className="flex flex-wrap gap-2 pt-1">
                        {m.attachments.map((att) =>
                          att.isImage ? (
                            <a
                              key={att.filename}
                              href={att.url}
                              target="_blank"
                              rel="noreferrer"
                              className="overflow-hidden rounded-xl border border-border bg-surface transition hover:border-accent"
                            >
                              {/* eslint-disable-next-line @next/next/no-img-element */}
                              <img
                                src={att.url}
                                alt={att.filename}
                                className="h-24 w-32 object-cover"
                              />
                              <div className="truncate px-2 py-1 font-mono text-[10px] text-muted">
                                {att.filename}
                              </div>
                            </a>
                          ) : (
                            <a
                              key={att.filename}
                              href={att.url}
                              download={att.filename}
                              className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-surface px-2.5 py-1.5 font-mono text-xs hover:border-accent"
                            >
                              <FileText className="h-3.5 w-3.5 text-accent" />
                              <span>{att.filename}</span>
                            </a>
                          )
                        )}
                      </div>
                    )}

                    {m.artifacts && m.artifacts.length > 0 && sessionId && (
                      <div className="flex flex-wrap gap-2 pt-1">
                        {m.artifacts.map((art) => (
                          <a
                            key={art.filename}
                            href={`/api/sessions/${sessionId}/files/work/${encodeURIComponent(
                              art.filename
                            )}`}
                            download={art.filename}
                            className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-surface px-3 py-1.5 text-xs font-medium hover:border-accent hover:text-accent"
                          >
                            <Download className="h-3.5 w-3.5" />
                            <span className="font-mono">{art.filename}</span>
                          </a>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              ))}

              {/* Icon-Only Fully Collapsible Progress Bar (Surajmaurya1/easyui/ai-agent-activity) */}
              {activities.length > 0 && (
                <AIAgentActivity
                  activities={activities}
                  isRunning={isBusy}
                  defaultCollapsed={true}
                />
              )}

              {/* Skeleton bubble while sending */}
              {isSending && (
                <div className="flex items-start gap-3.5">
                  <SkeletonAvatar size={28} />
                  <div className="flex-1 space-y-2 pt-1">
                    <Skeleton className="h-3 w-20" />
                    <SkeletonText lines={2} />
                  </div>
                </div>
              )}

              {/* Obsessively Crafted Real-Time Simulation Studio Instrument */}
              {sim && (
                <RealtimeSimCard
                  sim={sim}
                  isSimulating={isSimulating}
                  isCommitting={isCommitting}
                  onCommitPdf={onCommitPdf}
                />
              )}

              <div ref={endRef} />
            </div>
          </SkeletonReveal>
        </div>
      </div>

      {/* Official Surajmaurya1/easyui PromptInput */}
      <div className="shrink-0 bg-background px-5 pb-3.5 pt-1">
        <div className="mx-auto w-full max-w-[740px]">
          <PromptInput
            onSend={handlePromptSend}
            streaming={isSending}
            models={BAQOOL_MODELS}
            defaultModel="baqool-v2"
            allowAttachments
            accept={ACCEPTED_FILES}
            maxFiles={8}
            maxFileSizeMB={50}
            disabled={!sessionId}
            placeholder="メッセージ入力、または png・jpeg・jpg・pdf・jww・jwc 図面をドロップ..."
            hint="PNG / JPEG / JPG / PDF / JWW / JWC 対応"
          />
        </div>
      </div>
    </main>
  );
}
