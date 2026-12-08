// Typed API wrappers and pure formatting/aggregation helpers for Unity DevRun.
import { get } from "./requests";

export type DevRunKind = "character" | "boss" | "corridor";

export interface DevRunStatus {
  wfcheck: {
    configured: boolean;
    exists: boolean;
    available: boolean;
    path: string | null;
    error: string | null;
    configKey: string;
  };
  player: {
    configured: boolean;
    exists: boolean;
    available: boolean;
    path: string | null;
    reason: string | null;
    error: string | null;
    hint: string;
    configKey: string;
  };
  unityMode: boolean;
  gate: {
    slots: number | null;
    busy: number | null;
    holders: string[];
    available: boolean;
    priorityActive?: boolean;
    message: string;
  };
}

export interface DevBattleCharacterSpec {
  id: number;
  level?: number;
  evolution_level?: number;
  over_limit_step?: number;
  mana_node_ids?: "all" | "board1" | "none" | number[];
  awake?: boolean;
}

export interface DevBattleEquipmentSpec {
  id: number;
  level?: number;
  enhancement?: number;
}

export interface DevBattlePartySpec {
  characters: (DevBattleCharacterSpec | null)[];
  unison_characters: (DevBattleCharacterSpec | null)[];
  equipments: (DevBattleEquipmentSpec | null)[];
  ability_soul_ids: (number | null)[];
}

export interface DevBattleSpec {
  quest_category: number | string;
  quest_id: number;
  seed?: string;
  party: DevBattlePartySpec;
  skill_demo?: boolean;
  auto?: boolean;
  time_limit_sec?: number;
  result_path?: string;
}

export type DevBattleSettings = Required<Pick<DevBattleSpec, "auto" | "time_limit_sec">>;
export interface DevRunEntry {
  selector: string;
  kind: "boss_battle" | "advent_event" | "practice" | "hard_multi";
  category: 2 | 7 | 15 | 26;
  questId: number;
  logical: string;
  path: string[];
  group: string;
  phaseRefs: { logical: string; path: string[]; state?: string; resource?: string }[];
}

export interface DevRunCandidateRef {
  revision?: number | null;
  draftHash?: string;
  baseSnapshotSha256?: string;
  entry?: DevRunEntry;
}

interface DevRunSubject extends DevRunCandidateRef {
  kind: DevRunKind;
  id: string;
}

export type CharacterTrialBaseline =
  | { kind: "absent"; characterId: string }
  | { kind: "draft"; characterId: string; revision: number; draftHash: string }
  | { kind: "reference"; characterId: string };
export type BaselineQuest = Pick<DevBattleSpec, "quest_category" | "quest_id">;

type QuestBaseline = {
  kind: "same" | "reference" | "explicit" | "absent" | "disabled" | "invalid";
  questCategory: number | string;
  questId: number;
};

export type TrialBaseline = QuestBaseline
  | { kind: "absent" | "reference" | "invalid"; characterId: string }
  | { kind: "draft"; characterId: string; revision: number; draftHash: string };

export interface DevRunQuestOption {
  quest_category: number;
  quest_id: number;
  name: string;
  kind: string;
  selector?: string;
}

export interface DevRunPresets extends DevRunCandidateRef {
  element: string;
  defaultQuest: DevRunQuestOption;
  defaultParty: DevBattlePartySpec;
  soloParty: DevBattlePartySpec;
}

export interface ValidationIssue {
  table: string;
  row_key: string;
  column: string;
  error_code: string;
  message: string;
  layer: "L1" | "L2" | "L3" | string;
}

export interface ValidationTiming {
  build_ms?: number;
  run_ms?: number;
  total_ms?: number;
  cache_hit?: boolean;
}

export interface ValidationReport extends DevRunCandidateRef {
  ok: boolean;
  summary: {
    tables_checked: number;
    rows_checked: number;
    l2_checked: number;
    dsl_checked: number;
    assets_checked: number;
    l1_issues: number;
    l2_issues: number;
    l3_issues: number;
    target_tables: string[];
  };
  issues: ValidationIssue[];
  timing?: ValidationTiming;
  cached?: boolean;
  draftName?: string;
  devDataDir?: string;
  files?: string[];
}

export type ExportDestination = "overlay" | "full" | "server";
export type ExportFlag = "certificate" | "battle";

export interface DevRunExport extends DevRunCandidateRef {
  status?: "ready" | "blocked";
  blockers?: { code: string; pointer: string; message?: string }[];
  warnings?: string[];
  exportId: string;
  output: string;
  files: {
    logicalPath: string;
    destination: ExportDestination;
    flags: ExportFlag[];
  }[];
  counts: Record<ExportDestination, number>;
}

export interface DamageBreakdown {
  normalAttack: number;
  skill: number;
  powerFlip: number;
  powerFlipLv1?: number;
  powerFlipLv2?: number;
  powerFlipLv3?: number;
  ability: number;
  multiball: number;
}

export interface CharacterDamageSummary {
  slot: number;
  characterId: number;
  unisonCharacterId?: number | null;
  totalDamage: number;
  normalAttackDamage: number;
  skillDamageMain: number;
  skillDamageUnison: number;
  powerFlipDamage: number;
  abilityDamage: number;
  unisonAbilityDamage: number;
  damageTaken: number;
  damageReceiveCount: number;
  deathCount: number;
  skillInvokeCount: number;
  directAttackCount: number;
}

export interface SeedRunResult {
  seed: string;
  clear: boolean;
  outcome: string;
  frames: number;
  clearTime: number;
  battleScore: number;
  maxCombo: number;
  maxPower: number;
  totalDamage: number;
  totalDamageWithoutOverdamage?: number;
  damageBreakdown?: DamageBreakdown;
  byCharacter?: CharacterDamageSummary[];
  damageTaken: number;
  damageReceiveCount?: number;
  deathCount: number;
  elapsedWallMs?: number;
  exception?: string | null;
}

export interface MetricAggregate {
  mean: number | null;
  median: number | null;
  worst: number | null;
  best: number | null;
}

export interface SimulationSummary {
  seeds: number;
  clearCount: number;
  clearRate: number;
  clearTime: MetricAggregate;
  clearTimeClearedOnly?: MetricAggregate;
  totalDamage: MetricAggregate;
  damageTaken: MetricAggregate;
  deathCount: MetricAggregate;
  battleScore?: MetricAggregate;
  meanWallMs?: number;
}

export interface SimulationComparison {
  clearRateDelta: number;
  clearTimeMeanDelta: number | null;
  clearTimeMedianDelta: number | null;
  clearTimeWorstDelta: number | null;
  totalDamageMeanDelta: number | null;
  damageTakenMeanDelta: number | null;
  deathCountMeanDelta: number | null;
}

export interface SimulationReport extends DevRunCandidateRef {
  ok: boolean;
  questCategory: number;
  questId: number;
  auto: boolean;
  skillDemo: boolean;
  runs: SeedRunResult[];
  summary: SimulationSummary;
  baseline_runs?: SeedRunResult[] | null;
  baseline_summary?: SimulationSummary | null;
  baseline?: TrialBaseline | CharacterTrialBaseline;
  baselineError?: string;
  comparison?: SimulationComparison | null;
  timing?: ValidationTiming;
  cached?: boolean;
  draftName?: string;
  devDataDir?: string;
  spec?: DevBattleSpec;
}

export interface BattleResultPayload {
  clear: boolean;
  outcome: string;
  questCategory?: number;
  questId?: number;
  seed?: string;
  clearTime?: number;
  battleScore?: number;
  maxCombo?: number;
  totalDamage?: number;
  characterDeathCount?: number;
  frames?: number;
  exception?: string | null;
}

export interface BattleJob extends DevRunCandidateRef {
  specSha256?: string;
  id: string;
  kind: DevRunKind;
  subjectId: string;
  draftName: string;
  status: "queued" | "starting" | "running" | "completed" | "failed" | "cancelled";
  stageLabel: string;
  gate: DevRunStatus["gate"];
  devDataDir: string;
  specPath: string;
  resultPath: string;
  createdAt: string;
  startedAt: string | null;
  finishedAt: string | null;
  result: BattleResultPayload | null;
  error: string | null;
  exception: string | null;
  exitCode: number | null;
}

export interface LastSimulateEntry extends DevRunCandidateRef {
  draftName: string;
  questCategory: number;
  questId: number;
  revision: number | null;
  clearRate: number | null;
  clearCount: number | null;
  seeds: number | null;
  updatedAt: string;
}

export class DevRunError extends Error {
  constructor(message: string, readonly status: number, readonly code?: string, readonly path?: string | null,
    readonly logical?: string | null, readonly keyPath?: (string | number)[]) {
    super(message);
  }
}

function readToken(): string {
  if (typeof document === "undefined") return "";
  return document.querySelector<HTMLMetaElement>('meta[name="wf-studio-token"]')?.content ?? "";
}

async function postDevRun<T>(url: string, body: unknown, signal?: AbortSignal, keepalive = false): Promise<T> {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-WF-Studio-Token": readToken() },
    body: JSON.stringify(body),
    signal,
    keepalive,
  });
  const data = await response.json().catch(() => ({ error: `HTTP ${response.status}` }));
  if (!response.ok) {
    throw new DevRunError(data.error || `HTTP ${response.status}`, response.status, data.code, data.path, data.logical, data.keyPath);
  }
  return data as T;
}

export const devrunApi = {
  status: (signal?: AbortSignal) => get<DevRunStatus>("/api/devrun/status", signal),
  presets: (params: { characterId?: string; element?: string; revision?: number }, signal?: AbortSignal) => {
    const qs = new URLSearchParams();
    if (params.characterId) qs.set("characterId", params.characterId);
    if (params.element) qs.set("element", params.element);
    if (params.revision !== undefined) qs.set("revision", String(params.revision));
    const suffix = qs.toString() ? "?" + qs.toString() : "";
    return get<DevRunPresets>("/api/devrun/presets" + suffix, signal);
  },
  lastSimulate: (id: string, quest: DevRunQuestOption, signal?: AbortSignal) => {
    const query = new URLSearchParams({ kind: "boss", id, category: String(quest.quest_category), questId: String(quest.quest_id) });
    return get<{ last: LastSimulateEntry | null }>("/api/devrun/last-simulate?" + query, signal);
  },
  validate: (body: { kind: DevRunKind; id: string; allTables?: boolean; tables?: string[]; force?: boolean }, signal?: AbortSignal) =>
    postDevRun<ValidationReport>("/api/devrun/validate", body, signal),
  exportDraft: (body: DevRunSubject, signal?: AbortSignal) =>
    postDevRun<DevRunExport>("/api/devrun/export", body, signal),
  openExport: (exportId: string, signal?: AbortSignal) =>
    postDevRun<{ ok: boolean }>("/api/devrun/export/open", { exportId }, signal),
  simulate: (body: DevRunSubject & {
    spec: DevBattleSpec;
    seeds: number;
    seedList?: string[];
    baselineDir?: string;
    baselineDraftHash?: string;
    baselineCharacterId?: string;
    baselineQuest?: BaselineQuest;
    requestId?: string;
  }, signal?: AbortSignal) => postDevRun<SimulationReport>("/api/devrun/simulate", body, signal),
  battle: (body: DevRunSubject & { spec: DevBattleSpec; requestId: string }, signal?: AbortSignal) =>
    postDevRun<BattleJob>("/api/devrun/battle", body, signal),
  job: (id: string, signal?: AbortSignal) => get<BattleJob>(`/api/devrun/jobs/${encodeURIComponent(id)}`, signal),
  cancel: (id: string) => postDevRun<{ ok: boolean; id: string; status: string }>(`/api/devrun/jobs/${encodeURIComponent(id)}/cancel`, {}, undefined, true),
};

// ---------------------------------------------------------------------------
// Pure helpers (unit-tested in studio/tests/devrun.test.mjs)

export function draftRequestRevision(key: string): number | undefined {
  const value = /^([0-9]+)(?:-|$)/.exec(key);
  if (!value) return undefined;
  const revision = Number(value[1]);
  return Number.isSafeInteger(revision) ? revision : undefined;
}

export function devBattleSpec(
  quest: DevRunQuestOption, party: DevBattlePartySpec, settings: DevBattleSettings,
  options: Pick<DevBattleSpec, "seed" | "skill_demo"> = {},
): DevBattleSpec {
  return {
    quest_category: quest.quest_category, quest_id: quest.quest_id, party,
    auto: settings.auto, time_limit_sec: Math.min(600, Math.max(10, settings.time_limit_sec || 180)),
    skill_demo: false, ...options,
  };
}

export const SHARED_BATTLE_NOTICE = "共同决战仅支持校验和导出";

export function baselineLabel(baseline?: TrialBaseline): string | undefined {
  if (!baseline || !("questId" in baseline)) return undefined;
  const quest = `${baseline.questCategory}/${baseline.questId}`;
  switch (baseline.kind) {
    case "same": return `基底同关 ${quest}`;
    case "reference": return `参考关 ${quest}`;
    case "explicit": return `指定基底 ${quest}`;
    case "absent": return `基底缺少关卡 ${quest}，显示候选指标`;
    case "invalid": return `基底对照失败 ${quest}`;
    case "disabled": return undefined;
  }
}

export const DEFAULT_PRACTICE_QUEST: DevRunQuestOption = {
  quest_category: 15,
  quest_id: 1,
  name: "练习木桩",
  kind: "practice",
};

export function bossQuestCategory(kind: string): number {
  if (kind === "practice") return 15;
  if (kind === "advent" || kind === "advent_event") return 7;
  if (kind === "hard_multi") return 26;
  return 2; // boss_battle
}

export function questUnavailable(quest: DevRunQuestOption): string | null {
  if (quest.kind === "hard_multi" || quest.quest_category === 26) return "共同决战暂不支持数值预演和游戏内试战";
  return quest.quest_id > 0 && quest.quest_category > 0 ? null : "此关卡暂不支持数值预演和游戏内试战";
}

export function simulationErrors(report: SimulationReport): string[] {
  return [report.runs, report.baseline_runs].flatMap((runs, index) => (runs ?? [])
    .filter((run) => run.exception || run.outcome === "exception")
    .map((run) => (index === 0 ? "改后" : "改前") + "种子 " + run.seed + " · "
      + (run.exception || "执行异常").split(/\r?\n/)[0]));
}

export function clearedTimeMetric(report: SimulationReport) {
  const current = report.summary.clearTimeClearedOnly?.mean;
  const baseline = report.baseline_summary?.clearTimeClearedOnly?.mean;
  return { current, delta: current != null && baseline != null ? current - baseline : null };
}

export function battleIsActive(job: BattleJob): boolean {
  return job.status === "queued" || job.status === "starting" || job.status === "running";
}

function pausePoll(signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(signal.reason); return; }
    const stopped = () => { clearTimeout(timer); reject(signal.reason); };
    const timer = setTimeout(() => { signal.removeEventListener("abort", stopped); resolve(); }, 800);
    signal.addEventListener("abort", stopped, { once: true });
  });
}

export async function followBattle(
  created: BattleJob, signal: AbortSignal, publish: (job: BattleJob) => void,
  read = devrunApi.job, pause = pausePoll,
): Promise<void> {
  let current = created;
  while (!signal.aborted) {
    if (current.id !== created.id) throw new Error("试战任务标识不匹配");
    publish(current);
    if (!battleIsActive(current)) return;
    await pause(signal);
    if (signal.aborted) return;
    current = await read(created.id, signal);
  }
}

export function bossQuestOption(item: { id: string; name: string; kind: string; selector?: string }): DevRunQuestOption {
  const num = /^[0-9]+$/.test(item.id) ? Number(item.id) : 0;
  return {
    quest_category: bossQuestCategory(item.kind),
    quest_id: Number.isSafeInteger(num) && num > 0 && num <= 2147483647 ? num : 0,
    name: item.name || item.id,
    kind: item.kind,
    selector: item.selector,
  };
}

export function boundStageQuest(
  report: DevRunCandidateRef | null, revision: number | undefined, expected: DevRunQuestOption | undefined,
): DevRunQuestOption | null {
  const entry = report?.entry;
  if (!report?.draftHash || report.revision !== revision || !entry || !expected
      || entry.category === 26 || entry.category !== expected.quest_category
      || entry.questId !== expected.quest_id || entry.selector !== expected.selector) return null;
  return { ...expected, kind: entry.kind };
}

/** Parse wfcheck row_key like "1110031[0]", "111003/1", "111003" into key + rowIndex/level. */
export function parseIssueRowKey(rowKey: string): { key: string; rowIndex: number | null; level: string | null } {
  const trimmed = (rowKey || "").trim();
  const bracket = /^([^\[\]]+)\[(\d+)\]$/.exec(trimmed);
  if (bracket) {
    return { key: bracket[1], rowIndex: Number(bracket[2]), level: null };
  }
  const slash = /^([^/]+)\/(\d+)$/.exec(trimmed);
  if (slash) {
    return { key: slash[1], rowIndex: 0, level: slash[2] };
  }
  return { key: trimmed, rowIndex: null, level: null };
}

function compactUnit(value: number): { divisor: number; suffix: string; digits: number } | null {
  const abs = Math.abs(value);
  if (abs >= 1e9) return { divisor: 1e9, suffix: "B", digits: 2 };
  if (abs >= 1e6) return { divisor: 1e6, suffix: "M", digits: 2 };
  if (abs >= 1e4) return { divisor: 1e3, suffix: "k", digits: 1 };
  return null;
}

export function formatNumberCompact(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const unit = compactUnit(value);
  if (unit) return (value / unit.divisor).toFixed(unit.digits) + unit.suffix;
  if (Number.isInteger(value)) return value.toLocaleString("en-US");
  return value.toFixed(1);
}

export function formatSecondsMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return "—";
  return (ms / 1000).toFixed(1) + "s";
}

export type DeltaTone = "good" | "bad" | "neutral";

export function formatDelta(
  delta: number | null | undefined,
  opts: { lowerIsBetter?: boolean; kind: "pct" | "ms" | "damage" | "count";
    current?: number | null; baseline?: number | null },
): { text: string; tone: DeltaTone } {
  if (delta === null || delta === undefined || !Number.isFinite(delta)) {
    return { text: "—", tone: "neutral" };
  }
  const eps = opts.kind === "pct" ? 1e-4 : opts.kind === "ms" ? 50 : opts.kind === "damage" ? Number.EPSILON : 0.05;
  if (Math.abs(delta) < eps) {
    const text = opts.kind === "ms" ? "±0.0s"
      : opts.kind === "damage" && opts.baseline ? "±0 (0.00%)" : "±0";
    return { text, tone: "neutral" };
  }
  const positive = delta > 0;
  const sign = positive ? "+" : "";
  const good = opts.lowerIsBetter ? !positive : positive;
  let text: string;
  if (opts.kind === "pct") text = `${sign}${(delta * 100).toFixed(1)}%`;
  else if (opts.kind === "ms") text = `${sign}${(delta / 1000).toFixed(1)}s`;
  else if (opts.kind === "damage") {
    const unit = compactUnit(opts.current ?? delta);
    const scaled = delta / (unit?.divisor ?? 1);
    // Keep the card's unit and enough precision for small nonzero changes.
    const digits = Math.min(12, Math.max(unit?.digits ?? 0, -Math.floor(Math.log10(Math.abs(scaled)))));
    text = `${sign}${scaled.toLocaleString("en-US", { minimumFractionDigits: unit?.digits ?? 0,
      maximumFractionDigits: Math.max(1, digits) })}${unit?.suffix ?? ""}`;
    if (opts.baseline != null && opts.baseline > 0) {
      text += ` (${sign}${(delta / opts.baseline * 100).toFixed(2)}%)`;
    }
  }
  else text = `${sign}${delta.toFixed(2)}`;
  return { text, tone: good ? "good" : "bad" };
}

export interface BreakdownSegment {
  key: "normalAttack" | "skill" | "powerFlip" | "ability" | "multiball";
  label: string;
  value: number;
  pct: number;
}

const BREAKDOWN_FIELDS: { key: BreakdownSegment["key"]; label: string }[] = [
  { key: "normalAttack", label: "普攻" },
  { key: "skill", label: "技能" },
  { key: "powerFlip", label: "PF" },
  { key: "ability", label: "能力" },
  { key: "multiball", label: "协力球" },
];

export function aggregateBreakdown(runs: SeedRunResult[] | null | undefined): {
  total: number;
  segments: BreakdownSegment[];
} {
  if (!runs || runs.length === 0) {
    return { total: 0, segments: BREAKDOWN_FIELDS.map((f) => ({ ...f, value: 0, pct: 0 })) };
  }
  const sums: Record<BreakdownSegment["key"], number> = {
    normalAttack: 0, skill: 0, powerFlip: 0, ability: 0, multiball: 0,
  };
  for (const run of runs) {
    const b = run.damageBreakdown;
    if (!b) continue;
    sums.normalAttack += Number(b.normalAttack || 0);
    sums.skill += Number(b.skill || 0);
    sums.powerFlip += Number(b.powerFlip || 0);
    sums.ability += Number(b.ability || 0);
    sums.multiball += Number(b.multiball || 0);
  }
  const n = runs.length;
  const means = BREAKDOWN_FIELDS.map((f) => ({ ...f, value: sums[f.key] / n, pct: 0 }));
  const total = means.reduce((acc, s) => acc + s.value, 0);
  for (const seg of means) {
    seg.pct = total > 0 ? (seg.value / total) * 100 : 0;
  }
  return { total, segments: means };
}

export interface CharacterDamageRow {
  characterId: number;
  unisonCharacterId: number | null;
  slot: number;
  meanDamage: number;
  baselineDamage: number | null;
  deltaPct: number | null;
}

export function aggregateByCharacter(
  runs: SeedRunResult[] | null | undefined,
  baselineRuns: SeedRunResult[] | null | undefined,
): CharacterDamageRow[] {
  const collect = (list: SeedRunResult[] | null | undefined) => {
    const map = new Map<number, { sum: number; count: number; slot: number; unison: number | null }>();
    if (!list) return map;
    for (const run of list) {
      for (const ch of run.byCharacter ?? []) {
        const cur = map.get(ch.characterId) ?? { sum: 0, count: 0, slot: ch.slot, unison: ch.unisonCharacterId ?? null };
        cur.sum += Number(ch.totalDamage || 0);
        cur.count += 1;
        map.set(ch.characterId, cur);
      }
    }
    return map;
  };
  const after = collect(runs);
  const before = collect(baselineRuns);
  const rows: CharacterDamageRow[] = [];
  for (const [cid, entry] of after.entries()) {
    const meanDamage = entry.count ? entry.sum / entry.count : 0;
    const base = before.get(cid);
    const baselineDamage = base && base.count ? base.sum / base.count : null;
    const deltaPct = baselineDamage !== null && baselineDamage > 0
      ? ((meanDamage - baselineDamage) / baselineDamage) * 100
      : null;
    rows.push({
      characterId: cid,
      unisonCharacterId: entry.unison,
      slot: entry.slot,
      meanDamage,
      baselineDamage,
      deltaPct,
    });
  }
  rows.sort((a, b) => b.meanDamage - a.meanDamage || a.slot - b.slot);
  return rows;
}

// ---------------------------------------------------------------------------
// Recent quests and notifications for the server-owned clear-rate cache

const RECENT_QUESTS_KEY = "wf-studio-devrun-recent-quests-v1";
const clearRateListeners = new Set<(questId: string) => void>();

export function readRecentQuests(): DevRunQuestOption[] {
  if (typeof localStorage === "undefined") return [];
  try {
    const parsed = JSON.parse(localStorage.getItem(RECENT_QUESTS_KEY) || "[]");
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((q) => q && typeof q.quest_id === "number" && typeof q.name === "string" && !questUnavailable(q)).slice(0, 5);
  } catch {
    return [];
  }
}

export function pushRecentQuest(quest: DevRunQuestOption): DevRunQuestOption[] {
  if (quest.quest_category === 15 && quest.quest_id === 1) return readRecentQuests();
  const prev = readRecentQuests().filter(
    (q) => !(q.quest_category === quest.quest_category && q.quest_id === quest.quest_id),
  );
  const next = [quest, ...prev].slice(0, 5);
  if (typeof localStorage !== "undefined") {
    try { localStorage.setItem(RECENT_QUESTS_KEY, JSON.stringify(next)); } catch { /* ignore */ }
  }
  return next;
}

export function notifyBossSimulation(subjectId: string): void {
  clearRateListeners.forEach((fn) => fn(subjectId));
}

export function onBossClearRateChange(listener: (questKey: string) => void): () => void {
  clearRateListeners.add(listener);
  return () => { clearRateListeners.delete(listener); };
}

export function cloneParty(party: DevBattlePartySpec): DevBattlePartySpec {
  return JSON.parse(JSON.stringify(party));
}
