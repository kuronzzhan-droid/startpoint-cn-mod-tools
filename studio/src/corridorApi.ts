// 深渊回廊内容编辑 API（python -m wf.studio → /api/corridor/...）。
import type { BattleJob, DevRunExport } from "./devrunApi";
import { get, post } from "./api";

export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };

export interface DifficultyField {
  id: string;
  pointer: string;
  file: string | null;
  group: string;
  label: string;
  kind: "number" | "decimal" | "wide_integer";
  value: number | string;
  status: "verified" | "candidate" | "unavailable";
  reason: string;
}

export interface DifficultyView {
  profile: string | null;
  fields: DifficultyField[];
  a10_reference: { source_quest_id: number | string; target_hp: number | string; target_atk: number | string }[] | null;
  a10_hp_anchors: string[] | null;
  endless: {
    theme_pool: { solo: { id: string; name: string | null }[] } | null;
    elite_affixes: { id: string; weight_bps: number }[] | null;
    cycle_affixes: { id: string; weight_bps: number }[] | null;
    floors_per_map: number;
    maps_per_cycle: number;
  };
}

export interface Finding {
  code: string; severity: "block" | "warning"; pointer: string; entity_type: string | null;
  entity_id: string | null; message: string; related_ids: string[]; suggested_fix: string | null;
}
export interface Validation { revision: number; input_digest: string; blockers: number; warnings: number; findings: Finding[] }
export interface ReleaseSummary {
  id: string; content_version: string; workspace_revision: number; created_at: string; message: string;
  active_profile: string; source_version: string; validation_summary: { blockers: number; warnings: number; warning_codes: string[] };
}
export interface SnapshotMeta { id: string; revision: number; message: string; kind: string; created_at: string; digest: string }
export interface CorridorStatus {
  configured: boolean; hint?: string;
  config?: { sources: Record<string, boolean>; trialctl: boolean; trial: boolean };
  master?: { errors: string[]; tier_sha256: string | null; soul_sha256: string | null; source_version: string;
    status: string; runtime_tested: boolean; characters: number; excluded_characters: number; weapons: number;
    pending_weapons: number; souls: number; counts_by_tier?: Record<string, Record<string, number>> };
  workspace: null | { revision: number; source: Record<string, Json>; counts: Record<string, number>; active_profile: string;
    locks_ok: boolean; upstream_changed: string[] };
  validation?: Validation; releases?: ReleaseSummary[]; snapshots?: SnapshotMeta[];
}
export interface CommandResult { revision: number; validation: { blockers: number; warnings: number }; results: Record<string, Json>[] }

export interface PoolItem {
  id: string; name: string | null; code?: string; element: number | null; element_name: string; rarity?: number;
  official?: boolean; source_tier: number | null; effective_tier?: number | null; tier_name?: string | null; category?: string;
  in_pool: boolean; boss_playable?: boolean; override?: string | null; override_reason?: string | null;
  starter_derived?: boolean; starter_eligible?: boolean; min_act?: number | null; min_act_derived?: number | null;
  shop_price?: number | null; pool_check_ok?: boolean; pool_check_reasons?: string[]; excluded_reason?: string | null;
  policy: Record<string, Json>; group?: string; level_min?: number; level_max?: number; awakening_max?: number;
  enhancement_cap?: number; soul_id?: number | null; soul_excluded_reason?: string | null; first_seen?: string | null;
  source_equipment_ids?: string[]; level_max_soul?: number; starter_role?: string | null;
  tag_profiles?: Json[];
}
export interface PoolPage { revision: number; total: number; page: number; size: number; items: PoolItem[];
  summary: Record<string, Json>; boss_playable?: { enabled: boolean; min_act: number }; rules?: Record<string, Json> }

export type PoolKind = "characters" | "weapons" | "souls";
export type PoolEntry = "start" | "battle" | "shop" | "reroll";
export interface PoolIssue { code: string; path: string; message?: string }
export interface PoolField {
  id: string; status: "verified" | "candidate" | "unavailable";
  consumers: Record<string, { status: string; reason: string | null }>;
}
export interface ModWeight {
  enabled: boolean; tier4_factor: number; natural_share_cap: number; max_mod_per_offer: number;
}
export interface PoolContext {
  revision: number; identity?: string; mod_weight?: ModWeight; mod_weight_sha256?: string;
  fields?: PoolField[]; preview_available?: boolean; issue?: PoolIssue;
}
export interface PoolRequest { seed: number; element_mode: "fixed" | "all"; seats: number }
export interface PoolTrace extends Record<string, Json> { entry: PoolEntry; stage: string }
export interface PoolRun {
  matched: boolean; issues?: PoolIssue[]; difference?: { path: string };
  entries: Record<PoolEntry, PoolTrace[]>;
}
export interface PoolPreview {
  revision: number; request?: PoolRequest; baseline?: PoolRun; draft?: PoolRun;
  first_difference?: { path: string } | null; issue?: PoolIssue;
}

export interface RelicEntry {
  relic: Record<string, Json>; effects: Record<string, Json>[]; shape: "effect" | "effects";
  zh: { name?: string; desc?: string }; en: { name?: string; desc?: string };
  settled: { ok: boolean; reason?: string; effects?: Record<string, Json>[] }; settled_text: string[]; combat: boolean;
  policy: Record<string, Json>; findings: Finding[];
}
export interface EventOptionEntry { option_id: string | null; index: number; option: Record<string, Json>; zh?: string; en?: string }
export interface EventEntry {
  event: Record<string, Json>; options: EventOptionEntry[]; settled: { ok: boolean; reason?: string };
  zh: { title?: string; text?: string }; en: { title?: string; text?: string }; policy: Record<string, Json>; findings: Finding[];
}
export interface Tombstone { kind: string; id: string; at_revision: number; reason: string }
export interface EncounterEntry {
  quest_id: string; round: number; threat: number; element: number; kind_hint: string; label: string; mechanic_text: string;
  element_damage: Record<string, number>; rank?: number; excluded: boolean; acts: number[]; policy: Record<string, Json>;
}
export interface ActView { act: number; ranks: [number, number]; quests: string[]; size: number; boss: string | null;
  boss_by_element: Record<string, string | null>; excluded_by_element: Record<string, string[]> }
export interface ThemeHost {
  quest_id: number | string; source_quest_id: number | string; element: number;
  name: string | null; source_ref: string | null; native_background: string | null; native_manifest_hash: string | null;
  binding_resolved: boolean; resources_verified: boolean | null; coop_certified: boolean | null; pointer: string;
}
export interface EncounterTheme {
  theme_id: string; name: string | null; name_key: string | null; act_slots: number[];
  solo: boolean; coop: boolean; coop_declared: boolean; endless: boolean;
  resources_verified: boolean | null; coop_reason: string | null;
  map_bg: string[]; landmark_atlas: string | null; landmark_prefix: string | null; map_assets_verified: boolean | null;
  hosts: Record<string, ThemeHost[]>;
}
export interface EncounterThemeMatrix {
  themes: EncounterTheme[]; issues: { code: string; pointer: string }[];
}
export interface EncounterPage { revision: number; host: EncounterEntry[]; acts: ActView[]; problems: { act: number; message: string }[];
  theme_matrix?: EncounterThemeMatrix;
  excluded_rounds: number[]; boss_rounds: number[]; boss_elements: Record<string, Json>; threshold: number }
export interface RuleField { path: string; label: string; type: string; group: string; value: Json; present: boolean;
  min?: number; max?: number; options?: string[]; labels?: string[]; hint?: string; optional?: boolean }
export interface LocaleRow { key: string; zh: string | null; en: string | null; owner: [string, string] | null; missing: string[] }
export interface Registry {
  relic_kinds: Record<string, { label: string; unit?: string; value: string; min?: number; max?: number; combat?: boolean;
    extra?: Record<string, { label: string; value: string; min?: number; max?: number }> }>;
  event_kinds: Record<string, { label: string; value: string | null; min?: number; max?: number }>;
  rarities: Record<string, string>; elements: Record<string, string>; requires: Record<string, string>;
  templates: { relics: { id: string; label: string; rarity: string }[]; events: { id: string; label: string }[] };
}
export interface DiffResult {
  revision: number; against: string; label: string; readable: { area: string; entity: string; text: string }[];
  pointers: { path: string; op: string; before?: Json; after?: Json }[]; pointer_count: number;
  files: { name: string; before: string | null; after: string | null; server_reads: boolean }[];
  impact: { before: Record<string, Json>; after: Record<string, Json> };
}
export interface TrialActive { kind: string; label: string; version?: string; deployed_at?: string; note?: string }
export interface TrialStatus {
  status: { guard: string[]; ports: [number, number] | null; running: boolean | null; state?: string;
    listeners: Record<string, number[]> | null; recorded: Record<string, Json> | null; trialctl_output?: string };
  active: TrialActive; deploy_state: Record<string, Json> | null;
  open_runs: { run_id: string; player_id: number; status: string; floor?: number; error?: string }[];
}
export interface TrialPlan {
  guard: string[]; active: TrialActive; target: string; ports: [number, number] | null; blocked: boolean; needs_ack: boolean;
  manifest: Record<string, Json>;
  open_runs: { run_id: string | null; status?: string; floor?: number; breaking: string[]; notes: string[] }[];
}
export interface DeployEntry { at: string; action: string; from?: string; to?: string; result?: string;
  health?: Record<string, Json>; preflight?: Record<string, Json>; open_runs?: number; exit?: number }

export type ShopKind = "character" | "weapon" | "soul" | "relic" | "service";
export interface ShopField {
  role: string; path: string; value: Json; reason: string | null;
  label?: string; type?: string; min?: number; max?: number;
}
export interface ShopEntry { id: string; values: Record<string, Json>; reasons: Record<string, string | null> }
export interface ShopContext {
  revision: number; identity?: string; fields?: ShopField[]; entries?: Record<ShopKind, ShopEntry[]>;
  preview_available?: boolean; issue?: PoolIssue;
}
export interface ShopShelf {
  gold: number | string; refresh_count: number; discount: string | null;
  supply_slots: number | null; supplies_owned: number | null;
  stock: { slot: number; id: string | number; type: string; price: number | string | null;
    base_price: number | string | null; sold: boolean; half_price: boolean;
    unavailable_reason: string | null; duplicate_markup_bps: number | null; modes: string[] | null }[];
  services: Record<string, Json>;
}
interface ShopRun {
  matched: boolean; issues?: PoolIssue[]; difference?: { path: string };
  shops: { seat: number; node: number; before: ShopShelf | null; error?: { code: string };
    refresh?: { quoted: number | null; charged: number; error: string | null; shelf: ShopShelf | null }[] }[];
}
export interface ShopPreview {
  revision: number; request?: PoolRequest; issue?: PoolIssue; baseline?: ShopRun; draft?: ShopRun;
  first_difference?: { path: string } | null;
}

export type CorridorBattleJob = Pick<BattleJob, "id" | "status" | "stageLabel" | "error" | "result" | "exception">;
export type CorridorTicket = { jobId: string; seed: number; ticketSha256: string; revision: number; nodeId: string | number };

export const corridorWorkflow = {
  validate: (revision: number, signal?: AbortSignal) =>
    post<Validation>("/api/corridor/devrun/validate", { revision }, { signal, readonly: true }),
  export: (revision: number, inputDigest: string, signal?: AbortSignal) =>
    post<DevRunExport>("/api/corridor/devrun/export", { revision, inputDigest }, { signal }),
  capability: () => get<{ available: boolean; reason?: string }>("/api/corridor/devrun/status"),
  battle: ({ jobId, seed, ticketSha256, revision }: CorridorTicket) =>
    post<CorridorBattleJob>("/api/corridor/devrun/battle", { jobId, seed, ticketSha256, revision }),
  job: (id: string) => get<CorridorBattleJob>(`/api/corridor/devrun/jobs/${encodeURIComponent(id)}`),
  cancel: (id: string) => post<CorridorBattleJob>(`/api/corridor/devrun/jobs/${encodeURIComponent(id)}/cancel`, {}),
};

export const corridor = {
  status: () => get<CorridorStatus>("/api/corridor/status"),
  registry: () => get<Registry>("/api/corridor/registry"),
  characters: (q: string) => get<PoolPage>("/api/corridor/characters?" + q),
  character: (id: string) => get<{ revision: number; item: PoolItem; master: Record<string, Json> }>(`/api/corridor/characters/${id}`),
  weapons: (q: string) => get<PoolPage>("/api/corridor/weapons?" + q),
  souls: (q: string) => get<PoolPage>("/api/corridor/souls?" + q),
  shopRules: () => get<ShopContext>("/api/corridor/shop-rules"),
  previewShop: (revision: number, request: PoolRequest) =>
    post<ShopPreview>("/api/corridor/shop-rules/preview", { revision, ...request }),
  poolRules: () => get<PoolContext>("/api/corridor/pool-rules"),
  previewPools: (revision: number, request: PoolRequest) =>
    post<PoolPreview>("/api/corridor/pool-rules/preview", { revision, ...request }),
  relics: () => get<{ revision: number; relics: RelicEntry[]; tombstones: Tombstone[] }>("/api/corridor/relics"),
  events: () => get<import("./views/corridor/EventStoryEditor").StoryData & {
    events: EventEntry[]; tombstones: Tombstone[];
  }>("/api/corridor/events"),
  encounters: () => get<EncounterPage>("/api/corridor/encounters"),
  locales: (q: string) => get<{ revision: number; count: number; items: LocaleRow[]; totals: Record<string, number> }>("/api/corridor/locales?" + q),
  rules: () => get<{ revision: number; fields: RuleField[]; groups: Record<string, string>; rules: Json;
    difficulty?: DifficultyView }>("/api/corridor/rules"),
  validation: () => get<Validation>("/api/corridor/validation"),
  diff: (against: string) => get<DiffResult>("/api/corridor/diff?against=" + encodeURIComponent(against)),
  releases: () => get<{ releases: ReleaseSummary[] }>("/api/corridor/releases"),
  snapshots: () => get<{ snapshots: SnapshotMeta[] }>("/api/corridor/snapshots"),
  trial: () => get<TrialStatus>("/api/corridor/trial"),
  plan: (version: string) => get<TrialPlan>("/api/corridor/trial/plan?version=" + encodeURIComponent(version)),
  deploys: () => get<{ deploys: DeployEntry[] }>("/api/corridor/deploys"),
  audit: () => get<{ audit: Record<string, Json>[] }>("/api/corridor/audit"),
  importSource: (revision: number | null) => post<{ revision: number }>("/api/corridor/import/source", { revision }),
  importWorkspace: (revision: number, workspace: Json) => post<{ revision: number }>("/api/corridor/import/workspace", { revision, workspace }),
  commands: (revision: number, commands: Record<string, Json>[], message?: string) =>
    post<CommandResult>("/api/corridor/commands", { revision, commands, ...(message ? { message } : {}) }),
  build: (revision: number, message: string) => post<{ release: ReleaseSummary & { reused: boolean } }>("/api/corridor/build", { revision, message }),
  snapshot: (message: string) => post<{ snapshot: SnapshotMeta }>("/api/corridor/snapshots", { message }),
  restore: (id: string, revision: number) => post<{ revision: number }>(`/api/corridor/snapshots/${id}/restore`, { revision }),
  apply: (version: string, expected_active: string, acknowledge_open_runs: boolean, rollback = false) =>
    post<Record<string, Json>>(`/api/corridor/trial/${rollback ? "rollback" : "apply"}`, { version, expected_active, acknowledge_open_runs }),
  restoreOriginal: (expected_active: string) => post<Record<string, Json>>("/api/corridor/trial/restore-original", { expected_active }),
  stop: () => post<Record<string, Json>>("/api/corridor/trial/stop", {}),
  start: () => post<Record<string, Json>>("/api/corridor/trial/start", {}),
};

export const ELEMENTS: [string, string][] = [["1", "火"], ["2", "水"], ["3", "雷"], ["4", "风"], ["5", "光"], ["6", "暗"]];
export const short = (v: string | null | undefined) => (v ? v.replace(/^sha256:/, "").slice(0, 12) : "—");
