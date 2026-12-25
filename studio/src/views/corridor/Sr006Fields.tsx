import { useState } from "preact/hooks";
import type { Json } from "../../corridorApi";
import type { Row, SrTexts } from "./sr006Api";

export const input = (event: { currentTarget: HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement }) =>
  event.currentTarget.value;

export function Choices({ label, options, chosen, change }: {
  label: string; options: string[]; chosen: string[]; change: (next: string[]) => void;
}) {
  return <div class="cor-toolbar" role="group" aria-label={label}>
    {options.map((value) => <label key={value}>
      <input type="checkbox" checked={chosen.includes(value)} onChange={(event) =>
        change(event.currentTarget.checked ? [...chosen, value] : chosen.filter((item) => item !== value))} /> {value}
    </label>)}
  </div>;
}

function rowLabel(row: Row) {
  return [row.channel ?? row.effect, row.target, row.unit, row.growth ?? row.type, row.scope].filter(Boolean).join(" · ");
}

export function EffectRows({ label, rows, numeric, change, templates }: {
  label: string; rows: Row[]; numeric: string[]; change: (rows: Row[]) => void; templates?: Row[];
}) {
  const [template, setTemplate] = useState(0);
  if (!rows.length && !templates?.length) return null;
  const update = (index: number, key: string, value: Json) =>
    change(rows.map((row, at) => at === index ? { ...row, [key]: value } : row));
  return <fieldset><legend>{label}</legend>
    {rows.map((row, index) => <div class="cor-card" key={index}>
      <div class="mono small">{rowLabel(row)}</div>
      {templates && typeof row.target === "string" && <label>目标
        <select value={row.target} onChange={(event) => update(index, "target", input(event))}>
          {Array.from(new Set([row.target, ...templates.filter((candidate) => candidate.channel === row.channel
            && candidate.unit === row.unit).flatMap((candidate) => typeof candidate.target === "string" ? [candidate.target] : [])]))
            .map((value) => <option key={value} value={value}>{value}</option>)}
        </select>
      </label>}
      <div class="cor-toolbar small">
        {numeric.filter((key) => typeof row[key] === "string").map((key) =>
          <label key={key}>{key} <input class="num" aria-label={label + " " + (index + 1) + " " + key}
            type="text" inputMode="decimal" value={String(row[key])}
            onInput={(event) => update(index, key, input(event))} /></label>)}
        {templates && <button onClick={() => change(rows.filter((_, at) => at !== index))}>移除此行</button>}
      </div>
    </div>)}
    {templates?.length ? <div class="cor-toolbar">
      <select aria-label="效果行模板" value={template} onChange={(event) => setTemplate(Number(input(event)))}>
        {templates.map((row, index) => <option key={index} value={index}>{rowLabel(row)}</option>)}
      </select>
      <button disabled={!templates[template]} onClick={() => change([...rows, { ...templates[template] }])}>添加效果行</button>
    </div> : null}
  </fieldset>;
}

export function TextFields({ value, change }: { value: SrTexts; change: (next: SrTexts) => void }) {
  return <div class="cor-form">
    {(["name", "desc"] as const).flatMap((field) => (["zh", "en"] as const).map((language) => {
      const label = (field === "name" ? "名称" : "说明") + (language === "zh" ? "（中）" : "（英）");
      return <label key={field + language}>{label}
        <textarea rows={2} value={value[field][language]} onInput={(event) =>
          change({ ...value, [field]: { ...value[field], [language]: input(event) } })} />
      </label>;
    }))}
  </div>;
}
