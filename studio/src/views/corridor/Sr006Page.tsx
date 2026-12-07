import { useState } from "preact/hooks";
import { Notice } from "../common";
import { FindingList, Tag, useCorridor } from "./widgets";
import { Choices, EffectRows, TextFields, input } from "./Sr006Fields";
import { SuppliesPage } from "./SuppliesPage";
import type { Row, SrCatalog, SrEntry, SrKind, SrTexts } from "./sr006Api";

const route = (id: string) => "#/corridor/relics/" + encodeURIComponent(id);
const changeOnly = (base: Row, value: Row) => Object.fromEntries(
  Object.entries(value).filter(([key, item]) => JSON.stringify(item) !== JSON.stringify(base[key])),
);
const kindLabel = { relic: "遗物", supply: "补给" };
const stateLabel: Record<string, string> = { verified: "已验证", candidate: "候选", unavailable: "不可用" };
const rows = (value: Row[string] | undefined): Row[] => Array.isArray(value)
  ? value.filter((row): row is Row => row !== null && typeof row === "object" && !Array.isArray(row)) : [];
const strings = (value: Row[string] | undefined): string[] => Array.isArray(value)
  ? value.filter((item): item is string => typeof item === "string") : [];

function ItemEditor({ data, item }: { data: SrCatalog; item: SrEntry }) {
  const { run, revision, busy } = useCorridor();
  const [entry, setEntry] = useState(item.entry);
  const [definition, setDefinition] = useState(item.definition);
  const [texts, setTexts] = useState<SrTexts>(item.texts);
  const base = definition ?? entry;
  const rarities = Array.from(new Set(data.items.filter((row) => row.kind === item.kind)
    .map((row) => String((row.definition ?? row.entry).rarity))));
  const templates = Array.from(new Map(data.items.filter((row) => row.kind === item.kind)
    .flatMap((row) => rows(row.entry.effects)).map((row) =>
      [JSON.stringify([row.channel, row.target, row.unit, row.growth, row.scope]), row])).values());
  const patch = changeOnly(item.entry, entry);
  const definitionPatch = definition ? changeOnly(item.definition ?? {}, definition) : {};
  const textPatch = Object.fromEntries((["name", "desc"] as const)
    .filter((key) => JSON.stringify(texts[key]) !== JSON.stringify(item.texts[key]))
    .map((key) => [key, texts[key]]));
  const dirty = Object.keys(patch).length + Object.keys(definitionPatch).length + Object.keys(textPatch).length > 0;
  return <div class="cor-card">
    <h3>{item.id} · {String(base.name)}</h3>
    <div class="cor-form">
      <label>目录名称 <input value={String(base.name ?? "")} onInput={(event) => {
        const name = input(event);
        if (definition) setDefinition({ ...definition, name }); else setEntry({ ...entry, name });
      }} /></label>
      <label>稀有度 <select value={String(base.rarity ?? "")} onChange={(event) => {
        const rarity = input(event);
        if (definition) setDefinition({ ...definition, rarity }); else setEntry({ ...entry, rarity });
      }}>{rarities.map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
      {definition && <>
        <label>目录说明 <input value={String(definition.desc ?? "")}
          onInput={(event) => setDefinition({ ...definition, desc: input(event) })} /></label>
        <label><input type="checkbox" checked={definition.enabled === true}
          onChange={(event) => setDefinition({ ...definition, enabled: event.currentTarget.checked })} /> 可投放</label>
        <label><input type="checkbox" checked={definition.endless_only === true}
          onChange={(event) => setDefinition({ ...definition, endless_only: event.currentTarget.checked })} /> 无尽专属</label>
        <Choices label="适用模式" options={data.mode_options} chosen={strings(definition.modes)}
          change={(modes) => setDefinition({ ...definition, modes })} />
      </>}
    </div>
    <TextFields value={texts} change={setTexts} />
    <EffectRows label="票据效果行" rows={rows(entry.effects)} numeric={data.numeric_fields} templates={templates}
      change={(effects) => setEntry({ ...entry, effects })} />
    {definition && <>
      <EffectRows label="获得时结算" rows={rows(definition.fields)} numeric={["value", "base"]}
        change={(fields) => setDefinition({ ...definition, fields })} />
      <EffectRows label="原生能力行" rows={rows(definition.native)} numeric={["value", "base"]}
        change={(native) => setDefinition({ ...definition, native })} />
    </>}
    <fieldset><legend>获取与目标</legend>
      <Choices label="来源条件" options={data.source_options} chosen={strings(entry.source_limits)}
        change={(source_limits) => setEntry({ ...entry, source_limits })} />
      <label><input type="checkbox" checked={entry.shop_buyable === true}
        onChange={(event) => setEntry({ ...entry, shop_buyable: event.currentTarget.checked })} /> 目录标记可购</label>
      <div class="muted small">来源及可购标记属于候选字段，以现行投放规则和目录为准。</div>
      {item.kind === "supply" && <div>使用时机 {String(entry.use ?? "—")} · 适用 {String(entry.modes ?? "—")}</div>}
      {item.target && <div>目标限制 {item.target}</div>}
      {item.base_price != null && <div>基础价格 {item.base_price}
        {item.kind === "relic" && data.duplicate_markup_bps !== null &&
          <span> · 每多一件加价 {data.duplicate_markup_bps / 100}%</span>}</div>}
      {definition && <div class="mono small">{String(definition.required_hook ?? "")}</div>}
    </fieldset>
    <button class="primary" disabled={busy || !dirty || revision !== data.revision}
      onClick={() => run([{ op: "sr006.update", kind: item.kind, id: item.id,
        entry: patch, definition: definitionPatch, texts: textPatch }], kindLabel[item.kind] + " " + item.id)}>保存</button>
    <FindingList findings={item.findings} />
    <details class="small"><summary>消费来源与能力</summary>
      {data.fields.filter((field) => field.domain === (item.kind === "relic" ? "relics" : "supplies")).map((field) => <div key={field.id}>
        <span class="mono">{field.file ?? "待登记"}{field.pointer}</span>{" "}
        <Tag kind={field.status === "verified" ? "ok" : "warn"}>{stateLabel[field.status]}</Tag>
        {Object.entries(field.consumers).filter(([, value]) => value.reader).map(([consumer, value]) =>
          <div key={consumer}>{consumer} · {value.reader} {value.reason}</div>)}
      </div>)}
    </details>
  </div>;
}

export function Sr006Page({ data, id }: { data: SrCatalog; id?: string }) {
  const { run, revision, busy } = useCorridor();
  const item = data.items.find((row) => row.id === id);
  const [tab, setTab] = useState<SrKind>("relic");
  const kind = item?.kind ?? tab;
  const [filter, setFilter] = useState("");
  const [template, setTemplate] = useState("");
  const [newId, setNewId] = useState("");
  const items = data.items.filter((row) => row.kind === kind);
  const chosen = items.some((row) => row.id === template) ? template : items[0]?.id ?? "";
  return <>
    <div class="cor-toolbar">
      {(["relic", "supply"] as const).map((value) => <button key={value} aria-pressed={kind === value} onClick={() => {
        setTab(value);
        location.hash = "#/corridor/relics";
      }}>{kindLabel[value]}（{value === "relic" ? data.counts.relics + " + " + data.counts.endless_only : data.counts.supplies}）</button>)}
    </div>
    {kind === "supply" && <SuppliesPage key={data.revision} data={data} />}
    <div class="cor-split">
      <div>
        <div class="cor-toolbar">
          <input type="search" aria-label="筛选 ID 或名称" placeholder="筛选 ID 或名称" value={filter}
            onInput={(event) => setFilter(input(event))} />
        </div>
        <div class="cor-toolbar">
          <select aria-label="模板" value={chosen} onChange={(event) => setTemplate(input(event))}>
            {items.map((row) => <option key={row.id} value={row.id}>{row.id} · {String(row.entry.name ?? "")}</option>)}
          </select>
          <input aria-label="新条目 ID" placeholder="新条目 ID" value={newId} onInput={(event) => setNewId(input(event))} />
          <button class="primary" disabled={busy || data.revision !== revision || !chosen || !newId.trim()} onClick={async () => {
            const result = await run([{ op: "sr006.create", kind, id: newId.trim(), template: chosen }], "新建" + kindLabel[kind]);
            const created = result?.results[0]?.id;
            if (typeof created === "string") { setNewId(""); location.hash = route(created); }
          }}>从模板新建</button>
        </div>
        <div class="cor-list">
          {items.filter((row) => (row.id + " " + row.entry.name + " " + row.texts.name.zh)
            .toLowerCase().includes(filter.toLowerCase())).map((row) =>
              <button key={row.id} class={row.id === id ? "active" : ""} onClick={() => { location.hash = route(row.id); }}>
                <span class="id">{row.id}</span>
                <span>{row.texts.name.zh || String((row.definition ?? row.entry).name)}</span>
                {row.findings.length > 0 && <Tag kind="bad">阻断</Tag>}
              </button>)}
        </div>
      </div>
      {item ? <ItemEditor key={item.id + "/" + data.revision} item={item} data={data} /> :
        <Notice>选择{kindLabel[kind]}，或从现有条目新建草稿。</Notice>}
    </div>
  </>;
}
