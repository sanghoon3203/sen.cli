"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { LeftSidebar } from "@/components/left-sidebar";
import { EasyChatPane } from "@/components/easy-chat-pane";
import { TempControlPanel } from "@/components/temp-control-panel";
import { PluginsModal, SettingsModal } from "@/components/minimal-modals";
import type {
  AppSettings,
  FullSession,
  PluginItem,
  RecommendationAction,
  SessionListItem,
  ThermalMode,
} from "@/lib/types";

export default function HomePage() {
  const [bootLoading, setBootLoading] = useState(true);
  const [sessionLoading, setSessionLoading] = useState(true);
  const [sessions, setSessions] = useState<SessionListItem[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [session, setSession] = useState<FullSession | null>(null);
  const [plugins, setPlugins] = useState<PluginItem[]>([]);
  const [settings, setSettings] = useState<AppSettings>({
    lang: "ja",
    default_city: "札幌",
    default_mode: "heating",
    llm_provider: "auto",
  });

  // Modals
  const [pluginsOpen, setPluginsOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);

  // Right-panel live temperature & trial modification state
  const [mode, setMode] = useState<ThermalMode>("heating");
  const [outdoorTemp, setOutdoorTemp] = useState<number>(-10);
  const [sourceTemp, setSourceTemp] = useState<number>(32);
  const [grilleFilter, setGrilleFilter] = useState<boolean>(false);
  const [extraGrilles, setExtraGrilles] = useState<Record<string, number>>({});
  const [extraJintsuko, setExtraJintsuko] = useState<number[]>([]);
  const [isSimulating, setIsSimulating] = useState(false);
  const [isSending, setIsSending] = useState(false);
  const [isCommitting, setIsCommitting] = useState(false);

  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reqSeqRef = useRef(0);

  const syncControlsFromSession = useCallback((sess: FullSession) => {
    const m: ThermalMode = sess.mode === "cooling" ? "cooling" : "heating";
    setMode(m);
    const ctrl = sess.sim?.controls || sess.controls || {};
    setOutdoorTemp(ctrl.outdoor_temp ?? (m === "cooling" ? 32 : -10));
    setSourceTemp(ctrl.source_temp ?? (m === "cooling" ? 25 : 32));
    setGrilleFilter(Boolean(ctrl.grille_filter));
    setExtraGrilles(ctrl.extra_grilles || {});
    setExtraJintsuko(ctrl.extra_jintsuko || []);
  }, []);

  const refreshList = useCallback(async () => {
    const r = await fetch("/api/sessions");
    const data = await r.json();
    setSessions(data.sessions || []);
    return (data.sessions || []) as SessionListItem[];
  }, []);

  const loadSession = useCallback(
    async (sid: string) => {
      setSessionLoading(true);
      setActiveId(sid);
      try {
        const r = await fetch(`/api/sessions/${sid}`);
        if (!r.ok) return;
        const data = await r.json();
        setSession(data.session);
        syncControlsFromSession(data.session);
      } finally {
        setSessionLoading(false);
      }
    },
    [syncControlsFromSession]
  );

  useEffect(() => {
    (async () => {
      try {
        const [listRes, plugRes, setRes] = await Promise.all([
          fetch("/api/sessions").then((r) => r.json()),
          fetch("/api/plugins").then((r) => r.json()),
          fetch("/api/settings").then((r) => r.json()),
        ]);
        const list = (listRes.sessions || []) as SessionListItem[];
        setSessions(list);
        setPlugins(plugRes.plugins || []);
        setSettings((prev) => ({ ...prev, ...setRes }));
        setBootLoading(false);
        if (list.length > 0) {
          await loadSession(list[0].id);
        } else {
          setSessionLoading(false);
        }
      } catch (err) {
        console.error("Init error:", err);
        setBootLoading(false);
        setSessionLoading(false);
      }
    })();
  }, [loadSession]);

  const fireRealtimeSim = useCallback(
    (
      sid: string,
      payload: {
        mode: ThermalMode;
        outdoor_temp?: number | null;
        source_temp?: number | null;
        grille_filter: boolean;
        extra_grilles: Record<string, number>;
        extra_jintsuko: number[];
        reset?: boolean;
      },
      immediate = false
    ) => {
      if (debounceRef.current) clearTimeout(debounceRef.current);
      const run = async () => {
        const seq = ++reqSeqRef.current;
        setIsSimulating(true);
        try {
          const r = await fetch(`/api/sessions/${sid}/simulate`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          if (!r.ok) return;
          const data = await r.json();
          if (seq !== reqSeqRef.current) return;
          setSession(data.session);
          if (payload.reset || payload.outdoor_temp == null) {
            syncControlsFromSession(data.session);
          }
          setSessions((prev) =>
            prev.map((item) =>
              item.id === sid
                ? {
                    ...item,
                    summary_line: data.session.summary_line,
                    mode: data.session.mode,
                  }
                : item
            )
          );
        } finally {
          if (seq === reqSeqRef.current) setIsSimulating(false);
        }
      };

      if (immediate) {
        void run();
      } else {
        debounceRef.current = setTimeout(() => void run(), 60);
      }
    },
    [syncControlsFromSession]
  );

  const handleNewSession = async () => {
    setSessionLoading(true);
    try {
      const r = await fetch("/api/sessions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const data = await r.json();
      await refreshList();
      setSession(data.session);
      setActiveId(data.session.id);
      syncControlsFromSession(data.session);
    } finally {
      setSessionLoading(false);
    }
  };

  const handleDeleteSession = async (id: string, e: React.MouseEvent) => {
    e.stopPropagation();
    await fetch(`/api/sessions/${id}`, { method: "DELETE" });
    const nextList = await refreshList();
    if (activeId === id) {
      if (nextList.length > 0) {
        await loadSession(nextList[0].id);
      } else {
        setActiveId(null);
        setSession(null);
      }
    }
  };

  const handleSendChat = async (text: string, files: File[]) => {
    if (!activeId) return;
    setIsSending(true);
    try {
      const form = new FormData();
      form.append("message", text);
      files.forEach((f) => form.append("files", f));
      const r = await fetch(`/api/sessions/${activeId}/chat`, {
        method: "POST",
        body: form,
      });
      if (!r.ok) return;
      const data = await r.json();
      setSession(data.session);
      syncControlsFromSession(data.session);
      await refreshList();
    } finally {
      setIsSending(false);
    }
  };

  const handleCommitPdf = async () => {
    if (!activeId || isCommitting) return;
    setIsCommitting(true);
    try {
      const r = await fetch(`/api/sessions/${activeId}/commit`, { method: "POST" });
      if (!r.ok) return;
      const data = await r.json();
      setSession(data.session);
    } finally {
      setIsCommitting(false);
    }
  };

  const handleApplyRecommendation = (action: RecommendationAction) => {
    if (!activeId) return;
    if (action.type === "add_grille" && action.room_no != null) {
      const key = String(action.room_no);
      const nextG = { ...extraGrilles, [key]: (extraGrilles[key] || 0) + 1 };
      setExtraGrilles(nextG);
      fireRealtimeSim(
        activeId,
        {
          mode,
          outdoor_temp: outdoorTemp,
          source_temp: sourceTemp,
          grille_filter: grilleFilter,
          extra_grilles: nextG,
          extra_jintsuko: extraJintsuko,
        },
        true
      );
    } else if (action.type === "add_jintsuko" && action.crawl_no != null) {
      const nextJ = Array.from(new Set([...extraJintsuko, action.crawl_no]));
      setExtraJintsuko(nextJ);
      fireRealtimeSim(
        activeId,
        {
          mode,
          outdoor_temp: outdoorTemp,
          source_temp: sourceTemp,
          grille_filter: grilleFilter,
          extra_grilles: extraGrilles,
          extra_jintsuko: nextJ,
        },
        true
      );
    } else if (action.type === "set_source_temp" && action.value != null) {
      setSourceTemp(action.value);
      fireRealtimeSim(
        activeId,
        {
          mode,
          outdoor_temp: outdoorTemp,
          source_temp: action.value,
          grille_filter: grilleFilter,
          extra_grilles: extraGrilles,
          extra_jintsuko: extraJintsuko,
        },
        true
      );
    }
  };

  const handleSaveSettings = async (patch: Partial<AppSettings>) => {
    const next = { ...settings, ...patch };
    setSettings(next);
    await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
  };

  return (
    <div className="flex h-screen w-full overflow-hidden bg-background text-foreground">
      {/* LEFT TAB: + 新規セッション, プラグイン, 物件名+1行要約, 設定 */}
      <LeftSidebar
        loading={bootLoading}
        sessions={sessions}
        activeId={activeId}
        onNewSession={handleNewSession}
        onOpenPlugins={() => setPluginsOpen(true)}
        onOpenSettings={() => setSettingsOpen(true)}
        onSelectSession={loadSession}
        onDeleteSession={handleDeleteSession}
      />

      {/* CENTER CHAT TAB: Easy UI PromptInput + AIAgentActivity + Skeleton + Live Result */}
      <EasyChatPane
        sessionId={activeId}
        houseName={session?.house_name || "BAQOOL SIM"}
        loadingSession={sessionLoading}
        messages={session?.messages || []}
        sim={session?.sim || null}
        isSimulating={isSimulating}
        isSending={isSending}
        isCommitting={isCommitting}
        onSend={handleSendChat}
        onCommitPdf={handleCommitPdf}
      />

      {/* RIGHT TAB: 暖房・冷房温度調節 + BAQOOL 設計改善推奨事項 (Easy UI Alert) */}
      <TempControlPanel
        loading={sessionLoading}
        isSimulating={isSimulating}
        sim={session?.sim || null}
        mode={mode}
        outdoorTemp={outdoorTemp}
        sourceTemp={sourceTemp}
        grilleFilter={grilleFilter}
        extraGrilles={extraGrilles}
        extraJintsuko={extraJintsuko}
        onModeChange={(nextMode) => {
          if (!activeId) return;
          const nextOut = nextMode === "cooling" ? 32 : -10;
          const nextSrc = nextMode === "cooling" ? 25 : 32;
          setMode(nextMode);
          setOutdoorTemp(nextOut);
          setSourceTemp(nextSrc);
          setExtraGrilles({});
          setExtraJintsuko([]);
          fireRealtimeSim(
            activeId,
            {
              mode: nextMode,
              outdoor_temp: nextMode === "cooling" ? 32 : null,
              source_temp: nextMode === "cooling" ? 25 : null,
              grille_filter: false,
              extra_grilles: {},
              extra_jintsuko: [],
            },
            true
          );
        }}
        onOutdoorChange={(v) => {
          setOutdoorTemp(v);
          if (!activeId) return;
          fireRealtimeSim(activeId, {
            mode,
            outdoor_temp: v,
            source_temp: sourceTemp,
            grille_filter: grilleFilter,
            extra_grilles: extraGrilles,
            extra_jintsuko: extraJintsuko,
          });
        }}
        onSourceChange={(v) => {
          setSourceTemp(v);
          if (!activeId) return;
          fireRealtimeSim(activeId, {
            mode,
            outdoor_temp: outdoorTemp,
            source_temp: v,
            grille_filter: grilleFilter,
            extra_grilles: extraGrilles,
            extra_jintsuko: extraJintsuko,
          });
        }}
        onFilterChange={(v) => {
          setGrilleFilter(v);
          if (!activeId) return;
          fireRealtimeSim(
            activeId,
            {
              mode,
              outdoor_temp: outdoorTemp,
              source_temp: sourceTemp,
              grille_filter: v,
              extra_grilles: extraGrilles,
              extra_jintsuko: extraJintsuko,
            },
            true
          );
        }}
        onApplyRecommendation={handleApplyRecommendation}
        onResetAll={() => {
          if (!activeId) return;
          setExtraGrilles({});
          setExtraJintsuko([]);
          fireRealtimeSim(
            activeId,
            {
              mode,
              grille_filter: false,
              extra_grilles: {},
              extra_jintsuko: [],
              reset: true,
            },
            true
          );
        }}
      />

      {/* Modals */}
      <PluginsModal
        open={pluginsOpen}
        lang="ja"
        plugins={plugins}
        onClose={() => setPluginsOpen(false)}
      />
      <SettingsModal
        open={settingsOpen}
        settings={settings}
        onSave={handleSaveSettings}
        onClose={() => setSettingsOpen(false)}
      />
    </div>
  );
}
