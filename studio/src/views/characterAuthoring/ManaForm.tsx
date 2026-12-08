import { useEffect, useState } from "preact/hooks";
import { characterAuthoring, type AwakeningInput, type ManaInput, type ManaNode } from "../../characterAuthoringApi";
import { Field, NumberInput } from "./Fields";

const NODE_FIELDS = [
  ["slot", "槽"], ["x", "X"], ["y", "Y"], ["parent", "前置 ID"], ["mana_cost", "玛纳"],
] as const;

export function ManaForm({ value, awakening, setMana, setAwakening, cid }: {
  value?: ManaInput; awakening?: AwakeningInput; setMana: (input?: ManaInput) => void;
  setAwakening: (input?: AwakeningInput) => void; cid: string;
}) {
  const boards = value?.boards ?? {};
  const [paths, setPaths] = useState<string[]>([]);
  const [pathError, setPathError] = useState("");
  useEffect(() => {
    let active = true;
    characterAuthoring.templates().then((catalog) => { if (active) setPaths(catalog.manaPaths); },
      (error: Error) => { if (active) setPathError(error.message); });
    return () => { active = false; };
  }, []);
  const setBoard = (board: string, nodes: ManaNode[]) => {
    const next = { ...boards };
    if (nodes.length) next[board] = nodes;
    else delete next[board];
    setMana(Object.keys(next).length ? { boards: next, board2Window: next["2"] ? value?.board2Window : undefined } : undefined);
  };
  return <>
    <div data-authoring-field="mana">
      {pathError ? <p class="error-text" role="alert">{pathError}</p> : null}
      {["1", "2"].map((board) => <section class="ability" key={board} data-authoring-field={"mana." + board}>
        <header><h3>玛纳 {board} 板</h3><button type="button" class="small-btn" onClick={() => {
          const nodes = boards[board] ?? [];
          const slot = Math.max(0, ...nodes.map((node) => node.slot || 0)) + 1;
          setBoard(board, [...nodes, { slot, items: {}, road: "", pedestal: 0 } as ManaNode]);
        }}>添加节点</button></header>
        {boards[board]?.length ? <ManaNodes cid={cid} board={board} nodes={boards[board]} paths={paths} update={(nodes) => setBoard(board, nodes)} /> : null}
        {board === "2" && boards[board]?.length ? <div class="authoring-fields">
          {["开始", "结束"].map((label, index) => <Field key={label} label={"二板开放" + label} field={"mana.window." + index}>
            <input value={value?.board2Window?.[index] ?? ""} placeholder="YYYY-MM-DD HH:MM:SS" onInput={(e) => {
              const window: [string, string] = [...(value?.board2Window ?? ["", ""])];
              window[index] = e.currentTarget.value;
              setMana({ boards, board2Window: window });
            }} /></Field>)}</div> : null}
      </section>)}
    </div>
    <section class="ability" data-authoring-field="awake">
      <header><h3>觉醒</h3></header>
      <label><input type="checkbox" checked={!!awakening?.awake}
        onChange={(e) => setAwakening({ ...awakening, awake: e.currentTarget.checked ? {} as NonNullable<AwakeningInput["awake"]> : undefined })} /> 开启觉醒</label>
      {awakening?.awake ? <div class="authoring-fields">
        {([["level", "觉醒等级"], ["hpPerLargeNode", "每个大节点 HP"], ["atkPerLargeNode", "每个大节点 ATK"]] as const).map(([key, label]) =>
          <Field key={key} label={label} field={"awake." + key}><NumberInput min={0} value={awakening.awake?.[key]}
            update={(n) => setAwakening({ ...awakening, awake: { ...awakening.awake!, [key]: n } })} /></Field>)}
      </div> : null}
      <div class="authoring-fields">
        {([["skillEvolution", "技能进化文案键"], ["skillLevel", "技能等级文案键"]] as const).map(([key, label]) =>
          <Field key={key} label={label} field={"awake." + key}><input placeholder="逗号分隔" value={awakening?.upskill?.[key].join(",") ?? ""}
            onInput={(e) => {
              const previous = awakening?.upskill ?? { skillEvolution: [], skillLevel: [] };
              const next = { ...previous, [key]: e.currentTarget.value ? e.currentTarget.value.split(",").map((v) => v.trim()) : [] };
              setAwakening({ ...awakening, upskill: next.skillEvolution.length || next.skillLevel.length ? next : undefined });
            }} /></Field>)}
      </div>
      {awakening?.upskill ? <div class="toolbar"><button type="button" class="small-btn"
        onClick={() => setAwakening({ ...awakening, upskillText: { ...awakening.upskillText, "": "" } })}>添加私有文案</button></div> : null}
      {Object.entries(awakening?.upskillText ?? {}).map(([key, text], index) => <div key={index} class="toolbar">
        <Field label="私有文案键"><input value={key} onChange={(e) => {
          const next = { ...awakening?.upskillText }; delete next[key]; next[e.currentTarget.value] = text;
          setAwakening({ ...awakening, upskillText: next });
        }} /></Field>
        <Field label="正文"><input value={text} onInput={(e) => setAwakening({
          ...awakening, upskillText: { ...awakening?.upskillText, [key]: e.currentTarget.value },
        })} /></Field>
        <button type="button" class="small-btn" onClick={() => {
          const next = { ...awakening?.upskillText }; delete next[key]; setAwakening({ ...awakening, upskillText: next });
        }}>移除文案</button>
      </div>)}
    </section>
  </>;
}

function ManaNodes({ cid, board, nodes, paths, update }: {
  cid: string; board: string; nodes: ManaNode[]; paths: string[]; update: (nodes: ManaNode[]) => void;
}) {
  const set = (index: number, patch: Partial<ManaNode>) => update(nodes.map((node, i) => i === index ? { ...node, ...patch } : node));
  const idOf = (node: ManaNode) => node.node_id ?? Number(cid) * 2000 + Number(board) * 200 + node.slot;
  const coordinates = nodes.filter((node) => Number.isFinite(node.x) && Number.isFinite(node.y));
  const x = coordinates.map((n) => n.x);
  const y = coordinates.map((n) => n.y);
  const bounds = [Math.min(0, ...x) - 10, Math.min(0, ...y) - 10, Math.max(0, ...x) - Math.min(0, ...x) + 20,
    Math.max(0, ...y) - Math.min(0, ...y) + 20].join(" ");
  return <>
    <div class="authoring-table"><table class="compare-table"><thead><tr><th>节点 ID</th>
      {NODE_FIELDS.map(([, label]) => <th key={label}>{label}</th>)}<th>路径</th><th>底座</th><th>材料</th><th>操作</th>
    </tr></thead><tbody>{nodes.map((node, index) => {
      const field = `mana.${board}.${node.slot}`;
      return <tr key={index} data-authoring-field={field} data-mana-id={idOf(node)}>
        <td class="mono">{cid && node.slot ? idOf(node) : "—"}</td>
        {NODE_FIELDS.map(([key, label]) => <td key={key} data-authoring-field={field + "." + key}>
          <NumberInput label={`${board}板第 ${index + 1} 行 ${label}`} value={node[key]} update={(n) => set(index, { [key]: n })} />
        </td>)}
        <td data-authoring-field={field + ".road"}><select aria-label={`${board}板第 ${index + 1} 行路径`} value={node.road}
          onChange={(e) => set(index, { road: e.currentTarget.value })}>
          {!paths.includes("") && <option value="" disabled>选择路径</option>}
          {node.road && !paths.includes(node.road) && <option value={node.road} disabled>{node.road}（草稿原值）</option>}
          {paths.map((path) => <option key={path} value={path}>{path || "空路径"}</option>)}
        </select></td>
        <td data-authoring-field={field + ".pedestal"}><select aria-label={`${board}板第 ${index + 1} 行底座`} value={node.pedestal}
          onChange={(e) => set(index, { pedestal: Number(e.currentTarget.value) })}>
          <option value="0">小</option><option value="2">大</option></select></td>
        <td data-authoring-field={field + ".items"}><Materials items={node.items} update={(items) => set(index, { items })} /></td>
        <td><button type="button" class="small-btn" onClick={() => update(nodes.filter((_, i) => i !== index))}>移除</button></td>
      </tr>;
    })}</tbody></table></div>
    {coordinates.length ? <svg class="authoring-mana-preview" role="img" aria-label={`玛纳 ${board} 板连线预览`} viewBox={bounds}>
      {coordinates.map((node, i) => {
        const parent = coordinates.find((n) => idOf(n) === node.parent);
        return parent ? <line key={i} x1={parent.x} y1={parent.y} x2={node.x} y2={node.y} /> : null;
      })}
      {coordinates.map((node, i) => <g key={i}><circle cx={node.x} cy={node.y} r={node.pedestal === 2 ? 3 : 2} />
        <text x={node.x} y={node.y - 4} text-anchor="middle">{node.slot}</text></g>)}
    </svg> : null}
  </>;
}

function Materials({ items, update }: { items: Record<string, number>; update: (items: Record<string, number>) => void }) {
  return <details><summary>{Object.keys(items).length} 项</summary>
    {Object.entries(items).map(([key, cost], index) => <div class="toolbar" key={index}>
      <input aria-label="材料 ID" inputMode="numeric" value={key} onChange={(e) => {
        const next = { ...items }; delete next[key]; next[e.currentTarget.value] = cost; update(next);
      }} />
      <NumberInput label="数量" value={cost} update={(n) => update({ ...items, [key]: n ?? NaN })} min={1} />
      <button type="button" class="small-btn" onClick={() => { const next = { ...items }; delete next[key]; update(next); }}>移除</button>
    </div>)}
    <button type="button" class="small-btn" disabled={Object.hasOwn(items, "")}
      onClick={() => update({ ...items, "": NaN })}>添加材料</button>
  </details>;
}
