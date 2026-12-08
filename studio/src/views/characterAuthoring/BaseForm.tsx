import { useEffect, useState } from "preact/hooks";
import { BaseInput, characterAuthoring, GrowthRow, NewIdentity, TemplateCatalog } from "../../characterAuthoringApi";
import { Notice } from "../common";
import { Field, NumberInput, SelectField } from "./Fields";

const ELEMENTS = ["火", "水", "雷", "风", "光", "暗"];
const sampleLevels = (extended?: boolean) => extended ? [1, 80, 100, 120] : [1, 80, 100];
export const emptyBase: BaseInput = {
  templateId: "", identity: { rarity: 0, element: -1, races: [], type: -1, gender: "", stance: "" },
  growth: { samples: [] },
};

export function BaseForm({ value, update, identity, locked, focusField }: {
  value: BaseInput; update: (value: BaseInput) => void; identity: NewIdentity; locked: boolean; focusField?: string;
}) {
  const [catalog, setCatalog] = useState<TemplateCatalog | null>(null);
  const [error, setError] = useState("");
  const [rows, setRows] = useState<GrowthRow[] | null>(null);
  const [rowSource, setRowSource] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let active = true;
    characterAuthoring.templates().then((data) => { if (active) setCatalog(data); },
      (e: Error) => { if (active) setError(e.message); });
    return () => { active = false; };
  }, []);

  const source = JSON.stringify([identity, value.templateId, value.identity, value.growth.samples, value.growth.levels, value.growth.extendedOverLimit]);
  const traits = value.identity;
  const growth = value.growth;
  const templates = (catalog?.templates ?? []).filter((item) => item.rarity === traits.rarity && item.element === traits.element);
  const setIdentity = (patch: Partial<BaseInput["identity"]>, resetTemplate = false) =>
    update({ ...value, identity: { ...traits, ...patch }, templateId: resetTemplate ? "" : value.templateId });
  const setGrowth = (patch: Partial<BaseInput["growth"]>) => update({ ...value, growth: { ...growth, ...patch } });
  const setStat = (key: "samples" | "overrides" | "levels", level: number, hp?: number, atk?: number) => {
    const list = (growth[key] ?? []).filter(([l]) => l !== level);
    if (hp !== undefined || atk !== undefined) list.push([level, hp ?? NaN, atk ?? NaN]);
    setGrowth({ [key]: list.sort((a, b) => a[0] - b[0]) });
  };
  const preview = async () => {
    setBusy(true);
    setError("");
    try {
      // Generate the reference curve without overrides so clearing an override restores the reference row.
      const response = await characterAuthoring.growth(identity, { ...value, growth: { ...growth, overrides: undefined } });
      setRows(response.levels);
      setRowSource(source);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  useEffect(() => {
    if (focusField?.startsWith("growth.") && !locked && value.templateId && !growth.levels && source !== rowSource) void preview();
  }, [focusField, locked, value.templateId]);

  return <>
    <div class="authoring-fields">
      <SelectField label="属性" field="base.element" options={Object.fromEntries(ELEMENTS.map((label, i) => [i, label]))}
        value={traits.element < 0 ? "" : String(traits.element)} update={(v) => setIdentity({ element: v === "" ? -1 : Number(v) }, true)} />
      <SelectField label="星级" field="base.rarity" options={{ 1: "1★", 2: "2★", 3: "3★", 4: "4★", 5: "5★" }}
        value={traits.rarity ? String(traits.rarity) : ""} update={(v) => setIdentity({ rarity: Number(v) }, true)} />
      <SelectField label="同属性同星级底板" field="base.template" options={Object.fromEntries(templates.map((t) => [t.id, t.name + " · " + t.id]))}
        value={value.templateId} update={(templateId) => update({ ...value, templateId })} />
      <SelectField label="类型" field="base.type" options={catalog?.types ?? {}} value={traits.type < 0 ? "" : String(traits.type)}
        update={(v) => setIdentity({ type: v === "" ? -1 : Number(v) })} />
      <SelectField label="性别" field="base.gender" options={catalog?.genders ?? {}} value={traits.gender} update={(gender) => setIdentity({ gender })} />
      <SelectField label="定位" field="base.stance" options={catalog?.stances ?? {}} value={traits.stance} update={(stance) => setIdentity({ stance })} />
      <Field label="资源底座键" field="base.pedestal"><input value={value.resources?.pedestal_image ?? ""}
        onInput={(e) => update({ ...value, resources: e.currentTarget.value ? { pedestal_image: e.currentTarget.value } : undefined })} /></Field>
    </div>
    <fieldset data-authoring-field="base.races"><legend>种族</legend>
      <div class="toolbar">{Object.entries(catalog?.races ?? {}).map(([key, label]) => <label key={key}>
        <input type="checkbox" checked={traits.races.includes(key)}
          onChange={(e) => setIdentity({ races: e.currentTarget.checked ? [...traits.races, key] : traits.races.filter((r) => r !== key) })} /> {label}
      </label>)}</div>
    </fieldset>
    <h3 data-authoring-field="growth">成长曲线</h3>
    {traits.rarity === 5 || growth.extendedOverLimit ? <label>
      <input type="checkbox" checked={growth.extendedOverLimit ?? false}
        onChange={(e) => setGrowth({ extendedOverLimit: e.currentTarget.checked,
          samples: growth.samples?.filter(([l]) => e.currentTarget.checked || l <= 100),
          overrides: growth.overrides?.filter(([l]) => e.currentTarget.checked || l <= 100) })} /> Lv120（需要服务端资格）
    </label> : null}
    {growth.levels ? null : <StatTable rows={sampleLevels(growth.extendedOverLimit).map((l) =>
      growth.samples?.find(([level]) => level === l) ?? [l, NaN, NaN])}
      field="sample" onStat={(level, hp, atk) => setStat("samples", level, hp, atk)} />}
    <div class="toolbar">
      <button type="button" class="small-btn" disabled={locked || busy || !value.templateId} onClick={preview}>
        {busy ? "生成中……" : "生成并展开逐级表"}
      </button>
      <label>导入逐级 CSV（等级,HP,ATK）<input type="file" accept=".csv,text/csv" disabled={locked || busy} onChange={async (e) => {
        const file = e.currentTarget.files?.[0];
        if (!file) return;
        try {
          const levels = (await file.text()).trim().split(/\r?\n/).map((line) => line.trim().split(/\s*,\s*/));
          if (levels.some((row) => row.length !== 3 || row.some((cell) => !/^\d+$/.test(cell)))) {
            throw new Error("逐级 CSV 每行须填写等级、HP、ATK 三个整数。");
          }
          setGrowth({ levels: levels.map((row) => row.map(Number) as GrowthRow), samples: undefined, overrides: undefined });
          setRows(null);
          setError("");
        } catch (err) { setError((err as Error).message); }
      }} /></label>
      {growth.levels ? <button type="button" class="small-btn" onClick={() => setGrowth({ levels: undefined, overrides: undefined, samples: [] })}>改用采样点</button> : null}
    </div>
    {error ? <Notice kind="error">{error}</Notice> : null}
    {growth.levels || (source === rowSource && rows) ? <div class="authoring-table">
      <StatTable rows={(growth.levels ?? rows ?? []).map((row) => growth.overrides?.find(([l]) => l === row[0]) ?? row)}
        field="growth" onStat={(level, hp, atk) => {
          if (growth.levels) setStat("levels", level, hp, atk);
          else {
            const reference = rows?.find(([l]) => l === level);
            const nextHp = hp ?? reference?.[1];
            const nextAtk = atk ?? reference?.[2];
            if (reference?.[1] === nextHp && reference?.[2] === nextAtk) setStat("overrides", level);
            else setStat("overrides", level, nextHp, nextAtk);
          }
        }} />
    </div> : null}
  </>;
}

function StatTable({ rows, field, onStat }: {
  rows: GrowthRow[]; field: string; onStat: (level: number, hp?: number, atk?: number) => void;
}) {
  return <table class="compare-table"><thead><tr><th>等级</th><th>HP</th><th>ATK</th></tr></thead>
    <tbody>{rows.map(([level, hp, atk]) => <tr key={level} data-authoring-field={field + "." + level}>
      <th scope="row">Lv{level}</th>
      <td data-authoring-field={field + "." + level + ".hp"}><NumberInput min={0} label={`Lv${level} HP`} value={hp} update={(n) => onStat(level, n, atk)} /></td>
      <td data-authoring-field={field + "." + level + ".atk"}><NumberInput min={0} label={`Lv${level} ATK`} value={atk} update={(n) => onStat(level, hp, n)} /></td>
    </tr>)}</tbody>
  </table>;
}
