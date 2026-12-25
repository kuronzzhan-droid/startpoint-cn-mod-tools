import { useEffect, useState } from "preact/hooks";
import { corridor, Json, ModWeight, PoolContext, PoolEntry, PoolIssue, PoolKind, PoolPreview, PoolRequest, PoolRun } from "../../corridorApi";
import { Notice } from "../common";
import { useCorridor } from "./widgets";

const ENTRY_LABELS: Record<PoolEntry, string> = { start: "开局", battle: "战后", shop: "商店", reroll: "重抽" };
const STAGES: Record<string, string> = {
  result: "结果", load_policy: "入池策略", offer_policy: "幕与来源策略", reward_filter: "奖励候选",
  weapon_filter: "武器候选", soul_filter: "魂珠候选", character_filter: "角色候选", character_offer: "角色货架",
  seeded_order: "种子排序", draw: "抽取", offer_weights: "来源权重", mod_weight: "MOD 权重",
  mod_cap: "MOD 数量上限", mod_supply: "MOD 特殊槽", archetype_weight: "流派权重",
};

export function usePoolTarget() {
  const { status, revision, setError } = useCorridor();
  const bound = Boolean(status?.workspace?.source.rule_target);
  const [context, setContext] = useState<PoolContext | null>(null);
  useEffect(() => {
    if (!bound) return;
    let active = true;
    corridor.poolRules().then(result => { if (active) setContext(result); },
      (error: Error) => { if (active) setError(error.message); });
    return () => { active = false; };
  }, [bound, revision]);
  return { bound, context: bound && context?.revision === revision ? context : null };
}

function issueText(issue: PoolIssue) {
  return `${issue.code} ${issue.path}${issue.message ? " · " + issue.message : ""}`;
}

export function PoolActions({ kind, ids, context, clear }: {
  kind: PoolKind; ids: string[]; context: PoolContext | null; clear: () => void;
}) {
  const { run, busy } = useCorridor();
  if (!ids.length) return null;
  const fields = context?.fields ?? [];
  const group = kind.slice(0, -1);
  const field = (key: string) => fields.find(row => row.id === (key === "tier"
    ? "pools.tier_overlay#/tier_overrides/characters" : `pools.${group}_policy#/policy/${kind}/*/${key}`));
  const edit = (key: string, value: Json) => run([{ op: "pool.policy", kind, ids, [key]: value }], "卡池策略");
  const control = (key: string, label: string, choices: [string, Json][]) => {
    const cap = field(key);
    if (!cap) return null;
    const reason = Object.values(cap.consumers).map(x => x.reason).filter(Boolean).join("；");
    return (
      <label key={key} title={reason}>{label}{" "}
        <select aria-label={label} value="" disabled={busy || cap.status !== "verified"} onChange={e => {
          const select = e.currentTarget;
          const i = select.selectedIndex - 1;
          select.selectedIndex = 0;
          if (i >= 0) void edit(key, choices[i][1]);
        }}>
          <option value="">{cap.status === "verified" ? "设置" : "待消费证据"}</option>
          {choices.map(([text], i) => <option key={i} value={String(i)}>{text}</option>)}
        </select>
      </label>
    );
  };
  const bool: [string, Json][] = [["允许", true], ["禁止", false], ["恢复源值", null]];
  const tiers: [string, Json][] = [1, 2, 3, 4].map(n => [`T${n}`, n]);
  return (
    <div class="cor-card cor-toolbar">
      <b>已选 {ids.length} 项</b>
      {control("enabled", "入池", bool)}
      {control("starter_eligible", "开局资格", bool)}
      {control("min_act", "最早幕", [["第 1 幕", 1], ["第 2 幕", 2], ["第 3 幕", 3], ["恢复源值", null]])}
      {kind === "characters" && control("tier", "档位", [...tiers, ["恢复源档", "source"]])}
      {kind === "weapons" && control("tier_override", "档位", [...tiers, ["恢复源档", null]])}
      {control("soul_extractable", "魂珠提取", bool)}
      <button class="ghost" onClick={clear}>取消选择</button>
      {context?.issue ? <span>{issueText(context.issue)}</span> : null}
    </div>
  );
}

function WeightEditor({ context, value }: { context: PoolContext; value: ModWeight }) {
  const { busy, run } = useCorridor();
  const [draft, setDraft] = useState<ModWeight>(value);
  const field = context.fields?.find(row => row.id === "pools.mod_weight#/");
  const enabled = field?.status === "verified";
  const fields = [
    ["tier4_factor", "T4 权重系数", 1, "any"],
    ["natural_share_cap", "自然占比上限系数", 1, "any"],
    ["max_mod_per_offer", "单次 MOD 上限", 3, "1"],
  ] as const;
  return (
    <form class="cor-toolbar" onSubmit={e => {
      e.preventDefault();
      void run([{ op: "pool.mod_weight", patch: { ...draft } }], "MOD 权重");
    }}>
      <label><input type="checkbox" checked={draft.enabled} disabled={!enabled || busy}
        onChange={e => setDraft({ ...draft, enabled: e.currentTarget.checked })} /> MOD 权重启用</label>
      {fields.map(([id, label, max, step]) => (
        <label key={id}>{label} <input type="number" min={0} max={max} step={step} required
          disabled={!enabled || busy} value={draft[id]}
          onInput={e => setDraft({ ...draft, [id]: e.currentTarget.valueAsNumber })} /></label>
      ))}
      <button disabled={!enabled || busy || JSON.stringify(value) === JSON.stringify(draft)}>保存 MOD 权重</button>
      {!enabled && <span class="muted">待目标消费证据</span>}
    </form>
  );
}

function TraceSection({ run }: { run: PoolRun }) {
  const [open, setOpen] = useState<PoolEntry | null>(null);
  const [expanded, setExpanded] = useState<number | null>(null);
  return (
    <>
      {run.issues?.map(issue => <Notice key={issue.path} kind="error">{issueText(issue)}</Notice>)}
      {run.difference && <Notice kind="error">Node 与 QuickJS 首处差异 {run.difference.path}</Notice>}
      <div class="cor-toolbar" aria-label="抽取入口">
        {(Object.keys(ENTRY_LABELS) as PoolEntry[]).map(key => (
          <button type="button" key={key} aria-pressed={open === key}
            onClick={() => { setOpen(open === key ? null : key); setExpanded(null); }}>
            {ENTRY_LABELS[key]} ({run.entries[key].filter(x => x.stage === "result").length})
          </button>
        ))}
      </div>
      {open && run.entries[open].map((row, i) => (
        <div class="small" key={i}>
          <button type="button" class="ghost" aria-expanded={i === expanded}
            onClick={() => setExpanded(i === expanded ? null : i)}>
            {STAGES[row.stage] ?? row.stage}
            {row.run_id ? ` · ${String(row.run_id)}` : ""}
            {row.stream ? ` · ${String(row.stream)}` : ""}
            {Array.isArray(row.cards) ? ` · ${row.cards.length} 项` : ""}
            {Array.isArray(row.admitted) ? ` · 准入 ${row.admitted.length}` : ""}
            {Array.isArray(row.rejected) ? ` · 排除 ${row.rejected.length}` : ""}
          </button>
          {expanded === i && <pre class="mono table-wrap">{JSON.stringify(row, null, 2)}</pre>}
        </div>
      ))}
    </>
  );
}

export function PoolRulePanel({ context }: { context: PoolContext | null }) {
  const { revision, setError } = useCorridor();
  const [request, setRequest] = useState<PoolRequest>({ seed: 2654435761, element_mode: "fixed", seats: 1 });
  const [loading, setLoading] = useState(false);
  const [report, setReport] = useState<PoolPreview | null>(null);
  const [baseline, setBaseline] = useState(false);
  const ready = report?.revision === revision ? report : null;
  const result = baseline ? ready?.baseline : ready?.draft;
  if (!context) return <div class="loading">读取规则锁…</div>;
  return (
    <div class="cor-card">
      <h3>同种子卡池预览</h3>
      {context.issue && <Notice kind="error">{issueText(context.issue)}</Notice>}
      {context.mod_weight && <WeightEditor key={revision} context={context} value={context.mod_weight} />}
      <form class="cor-toolbar" onSubmit={async e => {
        e.preventDefault();
        setLoading(true);
        setReport(null);
        try { setReport(await corridor.previewPools(revision, request)); }
        catch (error) { setError((error as Error).message); }
        finally { setLoading(false); }
      }}>
        <label>种子 <input type="number" required min={0} max={4294967295} step={1} value={request.seed}
          onInput={e => setRequest({ ...request, seed: e.currentTarget.valueAsNumber })} /></label>
        <label>属性 <select value={request.element_mode} onChange={e =>
          setRequest({ ...request, element_mode: e.currentTarget.value === "all" ? "all" : "fixed" })}>
          <option value="fixed">单属性</option><option value="all">多属性</option>
        </select></label>
        <label>席位 <select value={String(request.seats)} onChange={e => setRequest({ ...request, seats: Number(e.currentTarget.value) })}>
          <option value="1">单人</option><option value="2">两席</option><option value="3">三席</option>
        </select></label>
        <button disabled={loading || !context.preview_available}>{loading ? "正在双端抽取…" : "预览"}</button>
      </form>
      {!context.issue && !context.preview_available && <Notice kind="warn">待接入审定的 Node / QuickJS 产物。</Notice>}
      {ready?.issue && <Notice kind="error">{issueText(ready.issue)}</Notice>}
      {result && <>
        <div class="cor-toolbar">
          <label><input type="checkbox" checked={baseline} onChange={e => setBaseline(e.currentTarget.checked)} />查看基线</label>
          <span>种子 {ready?.request?.seed} · 草稿 r{revision} · 战斗使用脚本结算</span>
          {(ready?.request?.seats ?? 1) > 1 && <span>商店从首战后的各席状态预览。</span>}
          {ready?.first_difference && <span class="mono">首处变化 {ready.first_difference.path}</span>}
        </div>
        <TraceSection key={String(baseline)} run={result} />
      </>}
    </div>
  );
}
