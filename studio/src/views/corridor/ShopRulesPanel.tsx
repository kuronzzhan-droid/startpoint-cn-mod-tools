import { useEffect, useState } from "preact/hooks";
import { corridor, Json, PoolIssue, PoolRequest, ShopContext, ShopEntry, ShopField, ShopKind, ShopPreview, ShopShelf } from "../../corridorApi";
import { Notice } from "../common";
import { useCorridor } from "./widgets";

const KINDS: Record<ShopKind, string> = {
  character: "角色", weapon: "武器", soul: "魂珠", relic: "遗物", service: "服务",
};
const SERVICES: Record<string, string> = {
  heal: "治疗", refresh: "刷新", upgrade_character: "角色强化", upgrade_weapon: "武器强化", extract_soul: "提取魂珠",
};
const PRICES: Record<string, string> = {
  common: "普通", uncommon: "稀有", rare: "罕见", shop: "商店专属",
  cleanse_base: "净化基础价", cleanse_step: "每次净化加价", slot_base: "腰带扩容基础价",
  slot_step: "每次腰带扩容加价", refresh_base: "配置中的刷新基价", duplicate_markup_bps: "重复遗物加价（基点）",
};
const SERVICE_QUOTES: Record<string, string> = {
  upgrade: "角色强化", weapon_upgrade: "武器强化", extract_soul: "提取魂珠", heal: "治疗", refresh: "刷新",
  cleanse_curse: "净化", expand_supply_slots: "腰带扩容", expand_team_cost: "队伍费用扩容",
};

function issueText(issue: PoolIssue) {
  return [issue.code, issue.path, issue.message].filter(Boolean).join(" · ");
}

function label(field: ShopField) {
  if (field.label) return field.label;
  const parts = field.path.split("/");
  const name = PRICES[parts.at(-1) ?? ""] ?? field.path;
  if (parts.includes("relic_prices")) return "遗物基价 · " + name;
  if (parts.includes("supply_prices")) return "补给基价 · " + name;
  return field.role === "r9" ? "R9 " + name : name;
}

function GlobalPrice({ field }: { field: ShopField }) {
  const { busy, run } = useCorridor();
  const [value, setValue] = useState(String(field.value));
  const name = label(field);
  const disabled = busy || !!field.reason;
  return <form class="cor-field" onSubmit={e => {
    e.preventDefault();
    void run([{ op: "shop.set", role: field.role, path: field.path,
      value: typeof field.value === "string" ? value : Number(value) }], name);
  }}>
    <span class="label">{name}</span>
    <input aria-label={name} type="number" min={field.min ?? 0} max={field.max ?? 10_000_000} step={1}
      value={value} required disabled={disabled} onInput={e => setValue(e.currentTarget.value)} />
    <button disabled={disabled || value === String(field.value)}>保存</button>
    {field.reason && <span class="small muted">{field.reason}</span>}
  </form>;
}

function ItemOverride({ kind, entry }: { kind: ShopKind; entry: ShopEntry }) {
  const { busy, run } = useCorridor();
  const [price, setPrice] = useState(String(entry.values.price_override ?? ""));
  const edit = (key: string, value: Json) => run([{ op: "shop.override", kind, id: entry.id, [key]: value }], "商店覆盖");
  return <div class="cor-toolbar">
    {(["enabled", "half_price_eligible"] as const).filter(key => key in entry.reasons).map(key => {
      const name = key === "enabled" ? "货架准入" : "半价资格";
      return <label key={key} title={entry.reasons[key] ?? undefined}>{name}{" "}
        <select aria-label={name} disabled={busy || !!entry.reasons[key]} value={String(entry.values[key] ?? "")}
          onChange={e => void edit(key, e.currentTarget.value === "" ? null : e.currentTarget.value === "true")}>
          <option value="">沿用基底</option><option value="true">允许</option><option value="false">禁用</option>
        </select>
      </label>;
    })}
    <form class="cor-toolbar" onSubmit={e => {
      e.preventDefault();
      void edit("price_override", price === "" ? null : Number(price));
    }}>
      <label>基价覆盖{" "}<input type="number" min={0} max={10_000_000} step={1} placeholder="沿用基底"
        value={price} disabled={busy || !!entry.reasons.price_override} onInput={e => setPrice(e.currentTarget.value)} /></label>
      <button disabled={busy || !!entry.reasons.price_override || price === String(entry.values.price_override ?? "")}>保存</button>
    </form>
    {Array.from(new Set(Object.values(entry.reasons).filter(Boolean))).map(reason =>
      <span key={reason} class="small muted">{reason}</span>)}
  </div>;
}

function Overrides({ entries }: { entries: NonNullable<ShopContext["entries"]> }) {
  const [kind, setKind] = useState<ShopKind>("service");
  const [id, setId] = useState("");
  const entry = entries[kind].find(row => row.id === id) ?? entries[kind][0];
  return <div>
    <h4>单品与服务覆盖</h4>
    <div class="cor-toolbar">
      <label>类型{" "}<select value={kind} onChange={e => { setKind(e.currentTarget.value as ShopKind); setId(""); }}>
        {Object.entries(KINDS).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
      </select></label>
      <label>条目{" "}<select value={entry?.id ?? ""} onChange={e => setId(e.currentTarget.value)}>
        {entries[kind].map(row => <option key={row.id} value={row.id}>{kind === "service" ? SERVICES[row.id] : row.id}</option>)}
      </select></label>
    </div>
    {entry && <ItemOverride key={kind + "/" + entry.id} kind={kind} entry={entry} />}
  </div>;
}

function Shelf({ shelf }: { shelf: ShopShelf }) {
  return <>
    <p class="small">金币 {shelf.gold} · 刷新 {shelf.refresh_count} 次
      {shelf.supply_slots !== null && <> · 腰带 {shelf.supplies_owned}/{shelf.supply_slots}</>}
      {shelf.discount !== null && <> · 补给折扣 {shelf.discount}</>}
    </p>
    <table class="cor-table small">
      <thead><tr><th>槽位</th><th>商品</th><th>基价</th><th>报价</th><th>状态</th></tr></thead>
      <tbody>{shelf.stock.map(row => <tr key={row.slot}>
        <td>{row.slot}</td><td>{KINDS[row.type as ShopKind] ?? ({ supply: "补给", growth_item: "成长道具" } as Record<string, string>)[row.type] ?? row.type} {row.id}</td>
        <td>{row.base_price ?? "—"}</td><td>{row.price ?? "—"}</td>
        <td>{[row.sold && "售罄", row.half_price && "半价", row.unavailable_reason,
          row.modes?.length === 1 ? (row.modes[0] === "solo" ? "仅单人" : "仅联机") : null,
          row.duplicate_markup_bps ? "重复加价 " + row.duplicate_markup_bps + " 基点" : null].filter(Boolean).join(" · ")}</td>
      </tr>)}</tbody>
    </table>
    <ul class="small">{Object.entries(SERVICE_QUOTES).flatMap(([key, name]) => {
      const nested = shelf.services[key];
      const direct = shelf.services[key + "_price"];
      const price = nested && typeof nested === "object" && !Array.isArray(nested) ? nested.price : direct;
      const reason = shelf.services[key + "_unavailable_reason"];
      return price == null && reason == null ? [] : [<li key={key}>{name} {String(price ?? reason)}</li>];
    })}</ul>
  </>;
}

function Preview({ available }: { available: boolean }) {
  const { revision, setError } = useCorridor();
  const [request, setRequest] = useState<PoolRequest>({ seed: 2654435761, element_mode: "fixed", seats: 1 });
  const [report, setReport] = useState<ShopPreview | null>(null);
  const [loading, setLoading] = useState(false);
  const [baseline, setBaseline] = useState(false);
  const result = baseline ? report?.baseline : report?.draft;
  return <>
    <h4>同种子货架预览</h4>
    {!available && <Notice kind="warn">等待接入审定的 Node / QuickJS 规则产物。</Notice>}
    <form class="cor-toolbar" onSubmit={async e => {
      e.preventDefault();
      setLoading(true);
      setReport(null);
      try { setReport(await corridor.previewShop(revision, request)); }
      catch (error) { setError((error as Error).message); }
      finally { setLoading(false); }
    }}>
      <label>种子 <input type="number" required min={0} max={4294967295} step={1} value={request.seed}
        onInput={e => setRequest({ ...request, seed: e.currentTarget.valueAsNumber })} /></label>
      <label>属性 <select value={request.element_mode} onChange={e =>
        setRequest({ ...request, element_mode: e.currentTarget.value === "all" ? "all" : "fixed" })}>
        <option value="fixed">单属性</option><option value="all">多属性</option>
      </select></label>
      <label>席位 <select value={request.seats} onChange={e => setRequest({ ...request, seats: Number(e.currentTarget.value) })}>
        <option value="1">单人</option><option value="2">两席</option><option value="3">三席</option>
      </select></label>
      <button disabled={!available || loading}>{loading ? "对拍中…" : "预览"}</button>
    </form>
    {report?.issue && <Notice kind="error">{issueText(report.issue)}</Notice>}
    {result && <>
      <div class="cor-toolbar">
        <label><input type="checkbox" checked={baseline} onChange={e => setBaseline(e.currentTarget.checked)} /> 查看基线</label>
        <span>种子 {report?.request?.seed} · 草稿 r{revision} · 战斗使用脚本结算</span>
        {report?.first_difference && <span class="mono">首处变化 {report.first_difference.path}</span>}
      </div>
      {result.issues?.map(issue => <Notice key={issue.path} kind="error">{issueText(issue)}</Notice>)}
      {result.difference && <Notice kind="error">Node / QuickJS 首处差异 {result.difference.path}</Notice>}
      {result.shops.map(visit => <details key={visit.seat} open={result.shops.length === 1}>
        <summary>席位 {visit.seat + 1} · 节点 {visit.node}</summary>
        {visit.before ? <Shelf shelf={visit.before} /> : <p>{visit.error?.code}</p>}
        {visit.refresh?.map((refresh, i) => <details key={i}>
          <summary>刷新 {i + 1} · 报价 {refresh.quoted ?? "—"} · 扣款 {refresh.charged}{refresh.error ? " · " + refresh.error : ""}</summary>
          {refresh.shelf && !refresh.error && <Shelf shelf={refresh.shelf} />}
        </details>)}
      </details>)}
    </>}
  </>;
}

export function ShopRulesPanel({ editRule }: { editRule: (field: ShopField) => preact.ComponentChildren }) {
  const { revision, setError } = useCorridor();
  const [context, setContext] = useState<ShopContext | null>(null);
  useEffect(() => {
    let active = true;
    corridor.shopRules().then(result => { if (active) setContext(result); },
      (error: Error) => { if (active) setError(error.message); });
    return () => { active = false; };
  }, [revision]);
  if (context?.revision !== revision) return <div class="loading">读取商店规则锁…</div>;
  if (context.issue) return <Notice kind="error">{issueText(context.issue)}</Notice>;
  return <div key={revision}>
    <p class="small muted">整局禁止卖出。篝火服务不含净化。联机预览取开局选卡后各席状态的同一商店分支。</p>
    <div class="cor-fields">
      {context.fields?.map(field => field.type === "element_rules" && !field.reason ?
        <div class="cor-field" key={field.role + field.path}><span class="label">{label(field)}</span>{editRule(field)}</div> :
        typeof field.value === "number" || typeof field.value === "string" ?
          <GlobalPrice key={field.role + field.path} field={field} /> :
          <div class="cor-field" key={field.role + field.path}><span class="label">{label(field)}</span>
            <span class="small muted">{JSON.stringify(field.value)} · {field.reason}</span></div>)}
    </div>
    {context.entries && <Overrides entries={context.entries} />}
    <Preview available={!!context.preview_available} />
  </div>;
}
