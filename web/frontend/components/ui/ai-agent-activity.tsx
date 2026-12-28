'use client';

/**
 * Surajmaurya1/easyui/ai-agent-activity — Refined into an icon-driven, fully collapsible architectural progress bar.
 * Zero ms counters; every step has a dedicated domain icon; collapses cleanly into a single hairline icon strip.
 */
import React, { useState, createContext, useContext } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import {
  AlertCircle,
  Check,
  CheckCircle2,
  ChevronDown,
  Cpu,
  FileCheck2,
  FileSearch,
  Maximize2,
  Minimize2,
  Pause,
  RotateCw,
  ShieldCheck,
  Thermometer,
  Wrench,
} from 'lucide-react';
import { cn } from '@/lib/utils';

export type ActivityType =
  | 'thinking'
  | 'searching'
  | 'reading'
  | 'writing'
  | 'tool_execution'
  | 'api_request'
  | 'database_query'
  | 'code_execution'
  | 'completed'
  | 'failed'
  | 'cancelled';

export type ActivityStatus = 'pending' | 'running' | 'success' | 'error' | 'cancelled';

export interface AgentActivityItemData {
  id: string;
  type: ActivityType;
  title: string;
  description?: string;
  status: ActivityStatus;
  duration?: string;
  timestamp?: string;
  metadata?: Record<string, any>;
  details?: {
    input?: string | Record<string, any>;
    output?: string | Record<string, any>;
    codeSnippet?: string;
    language?: string;
  };
}

interface AgentActivityContextValue {
  activities: AgentActivityItemData[];
  isRunning?: boolean;
  expandedIds: Set<string>;
  toggleExpand: (id: string) => void;
  expandAll: () => void;
  collapseAll: () => void;
}

const AgentActivityContext = createContext<AgentActivityContextValue | null>(null);

export function useAgentActivity() {
  const ctx = useContext(AgentActivityContext);
  if (!ctx) {
    throw new Error('AgentActivity subcomponents must be used within <AIAgentActivity>');
  }
  return ctx;
}

/** Semantic domain icon for each step type (all represented cleanly as icons). */
export function getSemanticStepIcon(type: ActivityType, status: ActivityStatus): React.ReactNode {
  if (status === 'running') {
    return <RotateCw className="h-3.5 w-3.5 animate-spin text-accent stroke-[2.2]" />;
  }
  if (status === 'error') {
    return <AlertCircle className="h-3.5 w-3.5 text-rose-500 stroke-[2]" />;
  }
  if (status === 'cancelled') {
    return <Pause className="h-3.5 w-3.5 text-muted-foreground stroke-[2]" />;
  }
  const cls =
    status === 'success'
      ? 'h-3.5 w-3.5 text-emerald-700 dark:text-emerald-400 stroke-[1.9]'
      : 'h-3.5 w-3.5 text-muted-foreground/60 stroke-[1.8]';
  switch (type) {
    case 'reading':
      return <FileSearch className={cls} />;
    case 'searching':
      return <ShieldCheck className={cls} />;
    case 'code_execution':
      return <Thermometer className={cls} />;
    case 'thinking':
      return <Wrench className={cls} />;
    case 'writing':
      return <FileCheck2 className={cls} />;
    default:
      return <Cpu className={cls} />;
  }
}

export const AgentActivityItem: React.FC<{
  activity: AgentActivityItemData;
  isLast?: boolean;
}> = ({ activity, isLast = false }) => {
  const { expandedIds, toggleExpand } = useAgentActivity();
  const isExpanded = expandedIds.has(activity.id);
  const hasDetails = Boolean(activity.details || activity.metadata);

  return (
    <div className="group relative flex items-start gap-3">
      {!isLast && (
        <div className="absolute bottom-[-12px] left-[13px] top-7 w-px bg-border/60" />
      )}

      <div className="relative z-10 mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center">
        <div
          className={cn(
            'flex h-7 w-7 items-center justify-center rounded-full border transition-all',
            activity.status === 'running'
              ? 'border-accent/40 bg-accent/10 ring-2 ring-accent/15'
              : activity.status === 'success'
              ? 'border-emerald-500/25 bg-emerald-500/10'
              : activity.status === 'error'
              ? 'border-rose-500/30 bg-rose-500/10'
              : 'border-border bg-subtle/60'
          )}
        >
          {getSemanticStepIcon(activity.type, activity.status)}
        </div>
        {activity.status === 'success' && (
          <span className="absolute -bottom-0.5 -right-0.5 flex h-3 w-3 items-center justify-center rounded-full bg-emerald-600 text-white ring-2 ring-surface">
            <Check className="h-2 w-2 stroke-[3]" />
          </span>
        )}
      </div>

      <div className="min-w-0 flex-1 pb-3.5">
        <div
          onClick={() => hasDetails && toggleExpand(activity.id)}
          role={hasDetails ? 'button' : undefined}
          tabIndex={hasDetails ? 0 : undefined}
          className={cn('select-none', hasDetails && 'cursor-pointer')}
        >
          <div className="flex items-center justify-between gap-2">
            <span
              className={cn(
                'truncate text-xs tracking-tight',
                activity.status === 'running'
                  ? 'font-semibold text-foreground'
                  : 'font-medium text-foreground/90'
              )}
            >
              {activity.title}
            </span>
            {hasDetails && (
              <ChevronDown
                className={cn(
                  'h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform duration-200',
                  isExpanded && 'rotate-180'
                )}
              />
            )}
          </div>
          {activity.description && (
            <p className="mt-0.5 text-[11.5px] leading-relaxed text-muted-foreground">
              {activity.description}
            </p>
          )}
        </div>

        <AnimatePresence initial={false}>
          {isExpanded && hasDetails && (
            <motion.div
              initial={{ height: 0, opacity: 0 }}
              animate={{ height: 'auto', opacity: 1 }}
              exit={{ height: 0, opacity: 0 }}
              transition={{ duration: 0.2, ease: [0.23, 1, 0.32, 1] }}
              className="overflow-hidden"
            >
              <div className="mt-2 space-y-1.5 rounded-lg border border-border/70 bg-subtle/50 p-2.5 font-mono text-[10.5px] text-muted-foreground">
                {activity.details?.input && (
                  <pre className="overflow-x-auto whitespace-pre-wrap">
                    {typeof activity.details.input === 'string'
                      ? activity.details.input
                      : JSON.stringify(activity.details.input, null, 2)}
                  </pre>
                )}
                {activity.details?.output && (
                  <pre className="overflow-x-auto whitespace-pre-wrap border-t border-border/60 pt-1.5 text-foreground/80">
                    {typeof activity.details.output === 'string'
                      ? activity.details.output
                      : JSON.stringify(activity.details.output, null, 2)}
                  </pre>
                )}
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </div>
  );
};

export interface AIAgentActivityProps {
  activities: AgentActivityItemData[];
  isRunning?: boolean;
  defaultCollapsed?: boolean;
  className?: string;
}

export const AIAgentActivity: React.FC<AIAgentActivityProps> = ({
  activities = [],
  isRunning = false,
  defaultCollapsed = true,
  className,
}) => {
  const [collapsed, setCollapsed] = useState(defaultCollapsed);
  const [expandedIds, setExpandedIds] = useState<Set<string>>(new Set());

  const toggleExpand = (id: string) => {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const expandAll = () => setExpandedIds(new Set(activities.map((a) => a.id)));
  const collapseAll = () => setExpandedIds(new Set());
  const allDetailsExpanded = activities.some((a) => a.details) && expandedIds.size > 0;
  const hasError = activities.some((a) => a.status === 'error');
  const allDone = activities.length > 0 && activities.every((a) => a.status === 'success');

  if (activities.length === 0) return null;

  return (
    <AgentActivityContext.Provider
      value={{ activities, isRunning, expandedIds, toggleExpand, expandAll, collapseAll }}
    >
      <div
        className={cn(
          'w-full overflow-hidden rounded-xl border border-border/80 bg-surface/90 text-foreground transition-colors',
          className
        )}
      >
        {/* Icon-Only Collapsible Bar Header */}
        <div
          onClick={() => setCollapsed((c) => !c)}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault();
              setCollapsed((c) => !c);
            }
          }}
          title={collapsed ? '進行状況を展開' : '進行状況を折りたたむ'}
          className="flex cursor-pointer select-none items-center justify-between gap-3 px-3.5 py-2 transition-colors hover:bg-subtle/50"
        >
          <div className="flex items-center gap-2 overflow-x-auto">
            {/* Master status icon */}
            <span
              className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full"
              title={isRunning ? '実行中' : hasError ? '確認必要' : '完了'}
            >
              {isRunning ? (
                <RotateCw className="h-3.5 w-3.5 animate-spin text-accent" />
              ) : hasError ? (
                <AlertCircle className="h-4 w-4 text-rose-500" />
              ) : allDone ? (
                <CheckCircle2 className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
              ) : (
                <Cpu className="h-3.5 w-3.5 text-muted-foreground" />
              )}
            </span>

            <span className="h-3.5 w-px shrink-0 bg-border" />

            {/* Compact Icon Train — every phase represented purely by its semantic icon */}
            <div className="flex items-center gap-1.5">
              {activities.map((act, idx) => (
                <React.Fragment key={act.id}>
                  <span
                    title={`${act.title}${act.description ? ` — ${act.description}` : ''}`}
                    className={cn(
                      'relative flex h-6 w-6 shrink-0 items-center justify-center rounded-full border transition-all hover:scale-105',
                      act.status === 'running'
                        ? 'border-accent/50 bg-accent/10 ring-2 ring-accent/20'
                        : act.status === 'success'
                        ? 'border-emerald-500/25 bg-emerald-500/10'
                        : act.status === 'error'
                        ? 'border-rose-500/35 bg-rose-500/10'
                        : 'border-border bg-subtle/60 opacity-60'
                    )}
                  >
                    {getSemanticStepIcon(act.type, act.status)}
                  </span>
                  {idx < activities.length - 1 && (
                    <span
                      className={cn(
                        'h-px w-3 shrink-0 rounded-full transition-colors',
                        act.status === 'success' ? 'bg-emerald-500/40' : 'bg-border'
                      )}
                    />
                  )}
                </React.Fragment>
              ))}
            </div>
          </div>

          {/* Right Icon Controls */}
          <div className="flex shrink-0 items-center gap-1">
            {!collapsed && activities.some((a) => a.details) && (
              <button
                type="button"
                title={allDetailsExpanded ? '詳細を折りたたむ' : '詳細をすべて展開'}
                onClick={(e) => {
                  e.stopPropagation();
                  if (allDetailsExpanded) collapseAll();
                  else expandAll();
                }}
                className="flex h-6 w-6 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-subtle hover:text-foreground"
              >
                {allDetailsExpanded ? (
                  <Minimize2 className="h-3.5 w-3.5" />
                ) : (
                  <Maximize2 className="h-3.5 w-3.5" />
                )}
              </button>
            )}
            <span className="flex h-6 w-6 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-subtle hover:text-foreground">
              <ChevronDown
                className={cn(
                  'h-4 w-4 transition-transform duration-200',
                  !collapsed && 'rotate-180'
                )}
              />
            </span>
          </div>
        </div>

        {/* Collapsible Timeline Body */}
        <AnimatePresence initial={false}>
          {!collapsed && (
            <motion.div
              key="timeline-body"
              initial={{ height: 0, opacity: 0 }}
              animate={{ height: 'auto', opacity: 1 }}
              exit={{ height: 0, opacity: 0 }}
              transition={{ duration: 0.24, ease: [0.23, 1, 0.32, 1] }}
              className="overflow-hidden border-t border-border/60"
            >
              <div className="px-4 pb-1 pt-4">
                {activities.map((activity, index) => (
                  <AgentActivityItem
                    key={activity.id}
                    activity={activity}
                    isLast={index === activities.length - 1}
                  />
                ))}
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </AgentActivityContext.Provider>
  );
};
