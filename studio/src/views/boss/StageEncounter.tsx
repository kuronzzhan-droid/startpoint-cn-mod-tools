import { useState } from "preact/hooks";
import { BossList, BossOptions, StageRead } from "../../bossApi";
import { QUEST_ELEMENTS } from "./bossModel";
import { Notice } from "../common";
import { StageEditorProps, StageField, StageOp, StageText } from "./StageForm";
import { moveWave, stageRequest } from "./stageAuthoring";

const MODE_LABEL = { single: "单人", multi: "协力", both: "单人／协力" };

export function StageEncounter({ draft, list, options, ...editor }: StageEditorProps & {
  draft: StageRead; list: BossList | null; options: BossOptions | null;
}) {
  const encounter = draft.encounter;
  const fields = [...new Set([
    ...(list?.items.map((item) => item.fieldData) ?? []),
    ...(options?.terrains?.flatMap((terrain) => terrain.fieldData) ?? []),
  ].filter(Boolean))].sort();
  const current = encounter?.terrain.waves.map((wave) => wave.name) ?? [];
  const [order, setOrder] = useState(current);
  const [source, setSource] = useState("");
  const [donor, setDonor] = useState("");
  const [donorWave, setDonorWave] = useState("0");
  const [transition, setTransition] = useState("");
  const [transitionWave, setTransitionWave] = useState("0");
  const [level, setLevel] = useState(String(encounter?.level ?? ""));
  const [element, setElement] = useState(String(encounter?.recommendedElement ?? 0));
  const [cooperative, setCooperative] = useState(encounter?.cooperative ?? false);
  const [mode, setMode] = useState("single");
  const [slot, setSlot] = useState("1");
  const [wave, setWave] = useState("0");
  const [kind, setKind] = useState("");
  const [enemy, setEnemy] = useState("");
  const [position, setPosition] = useState("");
  const [fixedElement, setFixedElement] = useState("");
  const [spawnInterval, setSpawnInterval] = useState("");
  const [clear, setClear] = useState(false);
  const [slotEdit, setSlotEdit] = useState(false);
  const [pendingDelete, setPendingDelete] = useState<string | null>(null);
  const orderChanged = order.join(",") !== current.join(",");
  const dirty = orderChanged || Boolean(donor) || slotEdit || Boolean(source) || Boolean(transition)
    || level !== String(encounter?.level ?? "") || element !== String(encounter?.recommendedElement ?? 0)
    || cooperative !== (encounter?.cooperative ?? false);
  const reset = () => {
    setOrder(current); setSource(""); setDonor(""); setTransition(""); setLevel(String(encounter?.level ?? ""));
    setElement(String(encounter?.recommendedElement ?? 0)); setCooperative(encounter?.cooperative ?? false);
    setSlotEdit(false); setPendingDelete(null);
  };
  const spec = {
    ...(!encounter ? { sourceFieldData: source.trim() } : {}),
    level: Number(level), recommendedElement: Number(element), cooperative,
    ...(orderChanged ? { waveOrder: order } : {}),
    ...(donor.trim() ? { append: [{ sourceFieldData: donor.trim(), wave: donorWave }] } : {}),
    ...(transition.trim() ? { transitionSource: { sourceFieldData: transition.trim(), wave: transitionWave } } : {}),
    ...(slotEdit ? { slots: [{ wave, mode, slot: Number(slot), code: clear ? null : enemy.trim(),
      ...(mode !== "both" && !clear && kind ? { kind: Number(kind) } : {}),
      ...(position.trim() && !clear ? { position: position.trim() } : {}),
      ...(fixedElement && !clear ? { element: Number(fixedElement) } : {}),
      ...(mode === "both" && spawnInterval && !clear ? { spawnInterval: Number(spawnInterval) } : {}),
    }] } : {}),
  };

  return <section class="boss-block" data-stage-anchor="encounter" tabIndex={-1}>
    <header><h3>波次与敌人</h3></header>
    <datalist id="stage-field-data">{fields.map((field) => <option key={field} value={field} />)}</datalist>
    <div class="param-fields">
      {!encounter && <StageText label="来源 field_data" field="sourceFieldData" value={source} set={setSource} list="stage-field-data" />}
      <StageText label="等级" field="level" type="number" value={level} set={setLevel} />
      <StageField label="推荐属性" field="recommendedElement">
        <select value={element} onChange={(e) => setElement(e.currentTarget.value)}>
          {QUEST_ELEMENTS.map((label, index) => <option key={index} value={String(index)}>{label}</option>)}
        </select>
      </StageField>
      <label class="check"><input type="checkbox" checked={cooperative} onChange={(e) => setCooperative(e.currentTarget.checked)} />协力阵容</label>
    </div>
    {encounter && <>
      <p class="small mono">{encounter.fieldData} · {encounter.zone}</p>
      <ul class="stage-wave-list" data-stage-key="waveOrder">
        {order.map((id, index) => <li key={id} data-stage-key={id}>
          <div class="header-actions">
            <strong>第 {index + 1} 波</strong><span class="mono muted">层 {id}</span>
            <button aria-label={`上移波次 ${id}`} disabled={index === 0} onClick={() => setOrder(moveWave(order, index, -1))}>↑</button>
            <button aria-label={`下移波次 ${id}`} disabled={index === order.length - 1} onClick={() => setOrder(moveWave(order, index, 1))}>↓</button>
            <button disabled={order.length === 1} aria-label={`删除波次 ${id}`} onClick={() => setPendingDelete(id)}>删除</button>
          </div>
          {pendingDelete === id && <Notice kind="warn">
            删除第 {index + 1} 波及其敌人和地形层？
            <button onClick={() => { setOrder(order.filter((item) => item !== id)); setPendingDelete(null); }}>确认删除</button>
            <button onClick={() => setPendingDelete(null)}>取消</button>
          </Notice>}
          <ul class="small">{encounter.enemies.filter((item) => String(item.wave) === id).map((item) =>
            <li key={`${item.kind}:${item.mode}:${item.slot}`}>
              <span title={item.code}>{MODE_LABEL[item.mode]} · {item.kind === "boss" ? "首领" : "杂兵"} ·
                {item.origin === "custom" ? "自定" : "原生"} · 槽 {item.slot} · Lv{item.level}</span>
            </li>)}</ul>
        </li>)}
        {donor && <li>新增波次 · <span class="mono">{donor}/{donorWave}</span></li>}
      </ul>
      <fieldset class="param-block"><legend>追加波次</legend><div class="param-fields">
        <StageText label="追加来源 field_data" field="append" value={donor} set={setDonor} list="stage-field-data" />
        <StageText label="追加来源波号" value={donorWave} set={setDonorWave} type="number" />
        <StageText label="出口来源 field_data（可选）" field="transitionSource" value={transition} set={setTransition} list="stage-field-data" />
        <StageText label="出口来源波号" value={transitionWave} set={setTransitionWave} type="number" />
      </div></fieldset>
      <fieldset class="param-block" data-stage-key="slots"><legend>敌人槽</legend>
        <label class="check"><input type="checkbox" checked={slotEdit} onChange={(e) => setSlotEdit(e.currentTarget.checked)} />修改敌人槽</label>
        {slotEdit && <div class="param-fields">
          <StageText label="投影后波号" value={wave} set={setWave} type="number" />
          <StageField label="阵容"><select value={mode} onChange={(e) => setMode(e.currentTarget.value)}>
            <option value="single">单人首领</option><option value="multi">协力首领</option><option value="both">杂兵</option>
          </select></StageField>
          <StageText label="槽号" value={slot} set={setSlot} type="number" />
          <label class="check"><input type="checkbox" checked={clear} onChange={(e) => setClear(e.currentTarget.checked)} />清空槽位</label>
          {!clear && <>
            <StageText label="原生敌档代码" value={enemy} set={setEnemy} />
            {mode !== "both" && <StageField label="首领类型"><select value={kind} onChange={(e) => setKind(e.currentTarget.value)}>
              <option value="">沿用类型</option><option value="0">StandardBoss</option><option value="1">GeneralBoss</option>
            </select></StageField>}
            <StageText label="命名站位（可选）" value={position} set={setPosition} />
            <StageText label="固定属性 1–6（可选）" value={fixedElement} set={setFixedElement} type="number" />
            {mode === "both" && <StageText label="出场间隔帧数（可选）" value={spawnInterval} set={setSpawnInterval} type="number" />}
          </>}
        </div>}
      </fieldset>
    </>}
    <StageOp {...editor} request={dirty && level && (encounter || source.trim()) ?
      stageRequest(draft, "stage_encounter", spec) : null} onReset={reset} />
  </section>;
}
