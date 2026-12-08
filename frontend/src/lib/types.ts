export type AgentId = "GPT_CODEX" | "CLAUDE_CODE" | "GPT_IMAGE";
export type Target = "GPT_CODEX" | "CLAUDE_CODE" | "TEAM";

export interface AppInfo {
  version: string;
  python: string;
  platform: string;
  machine: string;
  data_dir: string;
  default_projects_dir: string;
  roles: Record<AgentId, { name: string; title: string; tool: string }>;
  efforts: Record<string, string[]>;
}

export interface AgentStatus {
  agent: AgentId;
  display_name: string;
  installed: boolean;
  executable: string | null;
  version: string | null;
  compatible: boolean;
  missing_features: string[];
  logged_in: boolean;
  auth_method: string | null;
  auth_detail: string | null;
  error: string | null;
  state: "absent" | "obsolete" | "disconnected" | "ready";
  model: string | null;
  effort: string | null;
  running: RunInfo[];
  quota?: AgentQuota;
}

export interface AgentQuota {
  reached: boolean;
  used_percent?: number;
  window_minutes?: number | null;
  resets_at?: number | null;
  plan_type?: string | null;
  message?: string;
  hit_at?: number;
}

export interface ImageStatus {
  configured: boolean;
  model: string;
  models: string[];
  state: "unconfigured" | "ready" | "error";
  error: string | null;
  /** codex : outil image_gen de Codex (abonnement) ; api : clé d'API OpenAI. */
  provider?: "codex" | "api";
  detail?: string;
}

export interface Project {
  id: string;
  name: string;
  path: string;
  description: string;
  base_branch: string | null;
  test_command: string;
  created_at: number;
  updated_at: number;
  exists?: boolean;
  is_repo?: boolean;
  branch?: string | null;
  busy?: string | null;
}

export interface Conversation {
  id: string;
  project_id: string | null;
  title: string;
  kind: "chat" | "mission";
  created_at: number;
  updated_at: number;
}

export interface Message {
  id: string;
  conversation_id: string;
  role: "user" | "agent" | "system";
  agent: AgentId | null;
  kind: string;
  content: string;
  payload: any;
  run_id: string | null;
  mission_id: string | null;
  created_at: number;
}

export interface RunInfo {
  run_id: string;
  agent: AgentId;
  purpose: string;
  conversation_id: string | null;
  project_id: string | null;
  mission_id: string | null;
  task_id: string | null;
  started_at: number;
}

export interface NormEvent {
  type: string;
  [k: string]: any;
}

export interface LiveRun extends RunInfo {
  text: string;
  reasoning: string;
  steps: NormEvent[];
  status: "running" | "completed" | "failed" | "cancelled";
}

export interface Task {
  id: string;
  mission_id: string;
  seq: number;
  cycle: number;
  title: string;
  request: any;
  status: "PENDING" | "IN_PROGRESS" | "DONE" | "FAILED";
  assigned_to: AgentId;
  report: any;
  verification: any;
}

export interface Mission {
  id: string;
  project_id: string;
  conversation_id: string;
  objective: string;
  state: string;
  paused: number;
  cycle: number;
  max_cycles: number;
  branch: string | null;
  base_branch: string | null;
  plan: any;
  review: any;
  final_report: any;
  error: string | null;
  merged_sha: string | null;
  tasks: Task[];
  running: boolean;
  created_at: number;
}

export interface Approval {
  id: string;
  action: string;
  label: string;
  summary: string;
  details: any;
  ts: number;
}

export type View = "chat" | "team" | "history" | "settings" | "images";

/** Modèle proposé par Codex (catalogue du compte) ou Claude Code (alias officiels). */
export interface ModelOption {
  id: string;
  label: string;
  description?: string;
  efforts?: string[];
  default_effort?: string | null;
  hidden?: boolean;
  unavailable?: boolean;
  tier?: number;
}

export interface RoutingInfo {
  auto: boolean;
  table: Record<string, { model: string; effort: string }>;
  defaults: Record<string, { model: string; effort: string }>;
  labels: Record<string, string>;
  unavailable: Record<string, string[]>;
}
