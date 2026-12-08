import { useState } from "preact/hooks";
import { Finding, Json } from "../../corridorApi";
import { FindingList, useCorridor } from "./widgets";

type Pair = { zh: string; en: string };
type Effect = { type: string; value: Json; scope: string; runtime: string; trigger: string };
type TextOption = { key: string; label: Pair; result: Pair };
export interface StoryEntry {
  role: string;
  event: { event_id: string; title: string; weight?: number; conditions?: { all: { type: string; value: Json }[] }; options: {
    option_id: string; label_key: string; label?: string; label_en?: string;
    requires?: Record<string, number>; effects: Effect[];
  }[] };
  story: { title: Pair; body: Pair; options: TextOption[] } | null;
  pointer: string;
  story_pointer: string;
  editable: boolean;
  simple_option_ids: string[];
}
export interface StoryData {
  revision: number;
  stories: StoryEntry[];
  references: { id: string; kind: "relic" | "supply"; name: string }[];
  option_refs: Record<string, string[]>;
  story_findings: Finding[];
}
interface Option {
  key: number | string;
  option_id?: string;
  label: Pair;
  result: Pair;
  requires: Record<string, number>;
  effects: Effect[];
  refs: string[];
  editable: boolean;
}

const empty = (): Pair => ({ zh: "", en: "" });
const effectNames: Record<string, string> = {
  leave: "离开", gain_gold: "获得金币", lose_gold: "扣除金币", gain_lives: "回复生命",
  lose_lives: "扣除生命", gain_relic: "抽取遗物", enhance_weapon: "强化局内武器",
};
const requirementNames = { min_gold: "金币下限", min_lives: "生命下限", min_relics: "遗物下限" };

function effect(type: string): Effect {
  const value: Json = type === "leave" ? true : type === "gain_relic" ? { rarity: "random" }
    : type === "enhance_weapon" ? { selection: "one_run_unupgraded_nontemporary" } : 1;
  return { type, value, scope: "run", runtime: "server", trigger: "on_choose" };
}

function TextPair({ label, value, change }: { label: string; value: Pair; change: (pair: Pair) => void }) {
  return <>{(["zh", "en"] as const).map((lang) =>
    <label key={lang}>{label}（{lang === "zh" ? "中" : "英"}）
      <textarea value={value[lang]} onInput={(e) => change({ ...value, [lang]: e.currentTarget.value })} />
    </label>)}</>;
}

function StoryOption({ row, change, references }: {
  row: Option; change: (option: Option) => void; references: StoryData["references"];
}) {
  return <div class="cor-form">
    <TextPair label="选项" value={row.label} change={(label) => change({ ...row, label })} />
    <TextPair label="结果" value={row.result} change={(result) => change({ ...row, result })} />
    {Object.entries(requirementNames).map(([key, name]) => <label key={key}>{name}
      <input type="number" min="0" step="1" value={row.requires[key] ?? ""} onInput={(e) => {
        const requires = { ...row.requires };
        if (e.currentTarget.value === "") delete requires[key]; else requires[key] = e.currentTarget.valueAsNumber;
        change({ ...row, requires });
      }} />
    </label>)}
    <label>效果</label>
    <div>
      {row.effects.map((entry, i) => {
        const replace = (next: Effect) => change({ ...row, effects: row.effects.map((fx, j) => j === i ? next : fx) });
        return <div class="cor-toolbar" key={i}>
          {row.editable ? <>
            <select aria-label="效果" value={entry.type} onChange={(e) => replace(effect(e.currentTarget.value))}>
              {Object.entries(effectNames).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
            </select>
            {typeof entry.value === "number" ? <input aria-label="效果数值" type="number" min="0"
              max={entry.type.endsWith("_gold") ? 200 : 10} step="1" value={entry.value}
              onInput={(e) => replace({ ...entry, value: e.currentTarget.valueAsNumber })} /> : null}
            {entry.type === "gain_relic" ? <select aria-label="遗物稀有度" value={(entry.value as { rarity: string }).rarity}
              onChange={(e) => replace({ ...entry, value: { rarity: e.currentTarget.value } })}>
              <option value="random">随机</option><option value="common">普通</option><option value="rare">稀有</option>
              <option value="boss">首领</option>
            </select> : null}
            <button disabled={row.effects.length === 1}
              onClick={() => change({ ...row, effects: row.effects.filter((_, j) => i !== j) })}>删除效果</button>
          </> : <code>{entry.type} {JSON.stringify(entry.value)}</code>}
        </div>;
      })}
      {row.editable && row.effects.length < 8 ?
        <button onClick={() => change({ ...row, effects: [...row.effects, effect("leave")] })}>＋效果</button> : null}
    </div>
    <label>SR-006 候选引用</label>
    <div>
      {row.refs.map((id) => <button key={id} onClick={() => change({ ...row, refs: row.refs.filter((key) => key !== id) })}>
        {id} ×
      </button>)}
      {references.length ? <select aria-label="添加候选引用" value="" onChange={(e) => {
        const id = e.currentTarget.value;
        if (id) change({ ...row, refs: [...row.refs, id] });
        e.currentTarget.value = "";
      }}>
        <option value="">添加遗物或补给</option>
        {(["relic", "supply"] as const).map((kind) => <optgroup key={kind} label={kind === "relic" ? "遗物" : "补给"}>
          {references.filter((r) => r.kind === kind && !row.refs.includes(r.id))
            .map((r) => <option key={r.id} value={r.id}>{r.id} {r.name}</option>)}
        </optgroup>)}
      </select> : null}
    </div>
  </div>;
}

function optionDrafts(entry: StoryEntry, refs: StoryData["option_refs"]): Option[] {
  const texts = new Map(entry.story?.options.map((row) => [row.key, row]));
  return entry.event.options.map((row) => {
    const text = texts.get(row.label_key);
    return { key: row.option_id, option_id: row.option_id, label: text?.label ?? { zh: row.label ?? "", en: row.label_en ?? "" },
      result: text?.result ?? empty(), requires: Object.fromEntries(Object.entries(row.requires ?? {})
        .filter(([key]) => key in requirementNames)), effects: row.effects, refs: refs[row.option_id] ?? [],
      editable: entry.simple_option_ids.includes(row.option_id) };
  });
}

function Form({ entry, data, creating, done }: { entry: StoryEntry; data: StoryData; creating: boolean; done: (id: string) => void }) {
  const { run, busy, revision } = useCorridor();
  const [title, setTitle] = useState(creating ? empty() : entry.story?.title ?? { zh: entry.event.title, en: "" });
  const [body, setBody] = useState(creating ? empty() : entry.story?.body ?? empty());
  const [weight, setWeight] = useState(entry.event.weight ?? 1);
  const priorMissing = entry.event.conditions?.all.find((row) => row.type === "missing_lives_at_least")?.value;
  const [minMissing, setMinMissing] = useState(typeof priorMissing === "number" ? priorMissing : null);
  const [serial, setSerial] = useState(1);
  const original = optionDrafts(entry, data.option_refs);
  const newOption = (key: number): Option => ({ key, label: empty(), result: empty(), refs: [], requires: {},
    effects: [effect("leave")], editable: true });
  const [options, setOptions] = useState<Option[]>(creating ? [newOption(0)] : original);
  const move = (i: number, to: number) => {
    const next = options.slice();
    next.splice(to, 0, next.splice(i, 1)[0]);
    setOptions(next);
  };
  const save = async () => {
    const cmd: Record<string, Json> = { op: creating ? "event.story.create" : "event.story.update", role: entry.role,
      [creating ? "template" : "event_id"]: entry.event.event_id };
    if (creating || !entry.story || JSON.stringify(title) !== JSON.stringify(entry.story.title)) cmd.title = title as unknown as Json;
    if (creating || !entry.story || JSON.stringify(body) !== JSON.stringify(entry.story.body)) cmd.body = body as unknown as Json;
    if (creating || weight !== (entry.event.weight ?? 1)) cmd.weight = weight;
    if (minMissing !== (priorMissing ?? null)) cmd.min_missing_lives = minMissing;
    if (creating || !entry.story || JSON.stringify(options) !== JSON.stringify(original)) {
      const byID = new Map(original.map((row) => [row.option_id, row]));
      cmd.options = options.map((row) => {
        const before = byID.get(row.option_id);
        const patch: Record<string, Json> = row.option_id ? { option_id: row.option_id } : {};
        for (const key of ["label", "result", "requires", "effects", "refs"] as const) {
          if (key === "effects" && !row.editable) continue;
          if ((!entry.story && (key === "label" || key === "result"))
              || JSON.stringify(row[key]) !== JSON.stringify(before?.[key])) {
            patch[key] = row[key] as unknown as Json;
          }
        }
        return patch;
      });
    }
    if (Object.keys(cmd).length === 3) return;
    const result = await run([cmd], `故事 ${entry.event.event_id}`);
    if (result) done(String(result.results[0].event_id));
  };
  const shown = data.story_findings.filter((finding) => finding.entity_id === entry.event.event_id
    || [entry.pointer, entry.story_pointer].some((pointer) =>
      finding.pointer === pointer || finding.pointer.startsWith(pointer + "/")));
  return <div class="cor-card">
    <h3>{creating ? "新建故事事件" : `${entry.event.event_id} · ${entry.event.title}`}</h3>
    <div class="cor-form">
      <TextPair label="标题" value={title} change={setTitle} />
      <TextPair label="正文" value={body} change={setBody} />
      <label>抽取权重<input type="number" min="0" step="any" value={weight}
        onInput={(e) => setWeight(e.currentTarget.valueAsNumber)} /></label>
      <label>缺失生命下限<input type="number" min="1" max="25" step="1" value={minMissing ?? ""}
        onInput={(e) => setMinMissing(e.currentTarget.value === "" ? null : e.currentTarget.valueAsNumber)} /></label>
    </div>
    {options.map((row, i) => <div class="cor-option" key={row.key}>
      <div class="cor-option-head">
        <span class="mono">{row.option_id ?? "新选项"}</span>
        <span class="cor-toolbar">
          <button aria-label="上移选项" disabled={i === 0} onClick={() => move(i, i - 1)}>↑</button>
          <button aria-label="下移选项" disabled={i === options.length - 1} onClick={() => move(i, i + 1)}>↓</button>
          <button disabled={options.length <= 1} onClick={() => {
            if (window.confirm("删除这个选项？")) setOptions(options.filter((_, j) => j !== i));
          }}>删除</button>
        </span>
      </div>
      <StoryOption row={row} change={(next) => setOptions(options.map((item, j) => j === i ? next : item))}
        references={data.references} />
    </div>)}
    <div class="cor-toolbar">
      <button class="primary" disabled={busy || revision !== data.revision || !(weight > 0)} onClick={save}>保存</button>
      <button disabled={options.length >= 6} onClick={() => {
        setOptions([...options, newOption(serial)]);
        setSerial(serial + 1);
      }}>＋选项</button>
    </div>
    {creating ? null : <FindingList findings={shown} />}
  </div>;
}

export function EventStoryEditor({ data, initialId }: { data: StoryData; initialId?: string }) {
  const keyOf = (entry: StoryEntry) => `${entry.role}/${entry.event.event_id}`;
  const [selected, select] = useState(() => {
    const located = data.stories.find(item => item.event.event_id === initialId || keyOf(item) === initialId);
    return located ? keyOf(located) : "";
  });
  const [creating, setCreating] = useState(false);
  const entry = data.stories.find((item) => keyOf(item) === selected) ?? data.stories[0];
  if (!entry) return null;
  return <>
    <div class="cor-toolbar">
      <select aria-label={creating ? "故事模板" : "故事事件"} value={keyOf(entry)} onChange={(e) => select(e.currentTarget.value)}>
        {data.stories.map((item) => <option key={keyOf(item)} value={keyOf(item)}>
          {item.event.event_id} {item.event.title}{item.role === "event_extension" ? " · v3m" : " · v3h"}
        </option>)}
      </select>
      <button disabled={!creating && !entry.editable} onClick={() => setCreating(!creating)}>
        {creating ? "取消新建" : "＋从事件模板新建故事"}
      </button>
    </div>
    {entry.editable ? <Form key={`${keyOf(entry)}:${data.revision}:${creating}`} entry={entry} data={data} creating={creating}
      done={(id) => { select(`${entry.role}/${id}`); setCreating(false); }} />
      : <FindingList findings={data.story_findings.filter((f) => f.entity_id === entry.event.event_id)} />}
  </>;
}
