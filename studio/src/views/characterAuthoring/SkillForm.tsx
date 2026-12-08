import { useState } from "preact/hooks";
import { Field, JsonField } from "./Fields";
import { Notice } from "../common";

export function SkillForm({ value, update }: {
  value?: Record<string, unknown>; update: (value?: Record<string, unknown>) => void;
}) {
  const [mode, setMode] = useState(value?.tiers ? "tiers" : "template");
  const template = value?.template as { source?: { characterId?: string; key?: string } } | undefined;
  const [raw, setRaw] = useState(() => typeof value?.tiers === "string" ? value.tiers : value?.tiers ? JSON.stringify(value.tiers, null, 2) : "");
  const [error, setError] = useState("");
  const levels = Array.isArray(value?.levels) ? value.levels as string[] : [];
  return <>
    <div class="segmented" role="group" aria-label="技能方式">
      <button type="button" class={mode === "template" ? "on" : ""} onClick={() => setMode("template")}>原生模板</button>
      <button type="button" class={mode === "tiers" ? "on" : ""} onClick={() => setMode("tiers")}>独立 DSL</button>
    </div>
    {mode === "template" ? <div class="authoring-fields">
      <Field label="技能模板角色 ID" field="skill.template"><input value={template?.source?.characterId ?? ""}
        onInput={(e) => {
          const characterId = e.currentTarget.value;
          update({ template: { ...template, source: { characterId } }, levels });
        }} /></Field>
      <fieldset data-authoring-field="skill.levels"><legend>可达档位</legend>
        {["1", "2", "3"].map((level) => <label key={level}><input type="checkbox" checked={levels.includes(level)}
          onChange={(e) => update({ template: template ?? { source: {} },
            levels: e.currentTarget.checked ? [...levels, level].sort() : levels.filter((l) => l !== level) })} />{level} 档 </label>)}
      </fieldset>
    </div> : <>
      <JsonField label="分档原生行与 DSL（JSON）" field="skill.tiers" value={raw} update={(text) => { setRaw(text); setError(""); update({ tiers: text }); }} />
      <p class="hint">每个档位填写原生 row 和 DSL tree，由候选编译检查档位及引用。</p>
      <button type="button" class="small-btn" onClick={() => {
        try {
          const tiers = JSON.parse(raw);
          if (!tiers || Array.isArray(tiers) || typeof tiers !== "object") throw new Error("档位需要键值对象");
          update({ tiers }); setError("");
        } catch (e) { setError((e as Error).message); }
      }}>载入 DSL 档位</button>
    </>}
    {error ? <Notice kind="error">{error}</Notice> : null}
  </>;
}
