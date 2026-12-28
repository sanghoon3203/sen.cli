import type { AgentActivityItemData } from "@/components/ui/ai-agent-activity";
import type { AlertTone } from "@/components/ui/alert";

export type Lang = "ja" | "ko";
export type ThermalMode = "heating" | "cooling";

export interface SessionListItem {
  id: string;
  house_name: string;
  summary_line: string;
  mode: ThermalMode;
  updated_at: string;
}

export interface RoomSim {
  no: number;
  name: string;
  floor: string;
  cls: string;
  area_m2: number;
  temp: number;
  floor_surface_c?: number;
  operative_temp_c?: number;
  air_age_h?: number | null;
  grilles?: number;
  delta_temp: number;
  added_grilles?: number;
  poly?: number[][];
  cx?: number;
  cy?: number;
}

export interface FlowItem {
  from: number;
  to: number;
  q_m3h: number;
}

export interface RecommendationAction {
  type: "add_grille" | "add_jintsuko" | "set_source_temp";
  room_no?: number;
  crawl_no?: number;
  value?: number;
  label: string;
}

export interface RecommendationItem {
  id: string;
  tone: AlertTone;
  category: string;
  title: string;
  description: string;
  action?: RecommendationAction;
}

export interface SimState {
  mode: ThermalMode;
  elapsed_ms: number;
  project_name: string;
  controls: {
    outdoor_temp: number;
    source_temp: number;
    grille_filter: boolean;
    extra_grilles: Record<string, number>;
    extra_jintsuko: number[];
  };
  summary: {
    min_hab: RoomSim | null;
    max_hab: RoomSim | null;
    spread_c: number;
    load_kw: number;
    supply_m3h: number;
    exhaust_m3h: number;
    ach_h: number;
    passes_bsl?: boolean;
    bsl_note?: string;
    avg_1f_floor_c?: number;
    min_ot_c?: number;
    seasonal_stress?: Array<{ season: string; ok: boolean; note: string }>;
    summer_mold_guidance?: string;
    stair_draft?: string;
    passes: boolean;
    warnings: string[];
  };
  rooms: RoomSim[];
  flows?: FlowItem[];
  recommendations: RecommendationItem[];
  activities: AgentActivityItemData[];
}

export interface AttachmentItem {
  filename: string;
  ext: string;
  isImage: boolean;
  sizeBytes: number;
  url: string;
}

export interface ArtifactItem {
  filename: string;
  label: string;
  sizeBytes: number;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  attachments?: AttachmentItem[];
  artifacts?: ArtifactItem[];
  ts?: string;
}

export interface FullSession {
  id: string;
  house_name: string;
  summary_line: string;
  mode: ThermalMode;
  controls: {
    outdoor_temp?: number;
    source_temp?: number;
    grille_filter?: boolean;
    extra_grilles?: Record<string, number>;
    extra_jintsuko?: number[];
  };
  sim: SimState | null;
  messages: ChatMessage[];
  artifacts: ArtifactItem[];
}

export interface PluginItem {
  id: string;
  name: string;
  desc: string;
  enabled: boolean;
}

export interface AppSettings {
  lang: Lang;
  default_city: string;
  default_mode: ThermalMode;
  llm_provider: string;
}
