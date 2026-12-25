import { get, post } from "./api";
import type { Json } from "./corridorApi";

export type BattleSource = "script" | "real";
export type RunSide = "baseline" | "draft";
export interface SeedRun {
  floor: number;
  status: string;
  stop: string;
  cleared: boolean;
  path: { step: number; map_number: number; floor: number; node_id: number; kind: string }[];
  economy: { step: number; map_number: number; floor: number; gold: string | number;
    lives: string | number; max_lives: string | number; roster: number; relics: number; supplies: number }[];
  rejections: { step: number; op: string; error: string }[];
  battles: { step: number; floor: number; node_id: number; sha256: string; source: BattleSource | null;
    statistics?: { clear: boolean; elapsed_ms?: number; logical_damage?: number | string } }[];
}
export interface RunSummary {
  clear_rate: number | null;
  options_rejected: number;
  pool_frequency: Record<string, number>;
  theme_frequency: Record<string, number>;
  real_battle_statistics?: { count: number; clear_rate: number | null };
}
export interface PairedSeed {
  seed: number;
  baseline: SeedRun;
  draft: SeedRun;
  first_difference: { step: number | null; pointer: string; baseline: Json; draft: Json } | null;
}
export interface RunReport {
  revision: number;
  battle_source: BattleSource;
  pairs: PairedSeed[];
  summary: Record<RunSide, RunSummary>;
  unity_validation: { status: string; issues?: Json[] };
}
export interface RunJob {
  id: string;
  revision: number;
  status: "queued" | "running" | "cancelling" | "cancelled" | "completed" | "failed";
  cached: boolean;
  result: RunReport | null;
  error: { code: string; path?: string; message?: string } | null;
}

const url = "/api/corridor/simulate-run";
export const simulateRun = {
  status: () => get<{ available: boolean; battle_modes: BattleSource[]; job_id: string | null }>(url + "/status"),
  start: (request: Record<string, Json>) => post<RunJob>(url, request),
  job: (id: string, signal?: AbortSignal) => get<RunJob>(url + "/jobs/" + id, signal),
  cancel: (id: string) => post<RunJob>(url + "/jobs/" + id + "/cancel", {}),
};
