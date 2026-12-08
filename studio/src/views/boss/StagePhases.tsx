import { useState } from "preact/hooks";
import { StageRead } from "../../bossApi";
import { StageEditorProps, StageField, StageNeedsEncounter, StageOp, StageText } from "./StageForm";
import { stageRequest } from "./stageAuthoring";

export function StagePhases({ draft, ...editor }: StageEditorProps & { draft: StageRead }) {
  const phase = [...draft.checks].reverse().find((check) => check.rule === "boss.stage-phases" && !check.blocking);
  const [kind, setKind] = useState(phase?.kind ?? "general");
  const [action, setAction] = useState("state");
  const [fields, setFields] = useState<Record<string, string>>({});
  const [dirty, setDirty] = useState(false);
  const value = (key: string) => fields[key]?.trim() ?? "";
  const number = (key: string) => Number(value(key));
  const field = (key: string, label: string, type?: string) =>
    <StageText field={key} label={label} type={type} value={fields[key] ?? ""}
      set={(text) => { setFields({ ...fields, [key]: text }); setDirty(true); }} />;
  const reset = () => { setFields({}); setAction("state"); setKind(phase?.kind ?? "general"); setDirty(false); };
  const spec: Record<string, unknown> = { kind, level: draft.encounter?.level };
  if (!phase) spec.sourceEnemyCode = value("sourceEnemyCode");
  if (kind === "standard" && value("state") && (value("frames") || value("threshold"))) {
    spec.parameters = [{ state: value("state"), ...(value("form") ? { form: number("form") } : {}),
      ...(value("frames") ? { intervalFrames: number("frames") } : {}),
      ...(value("threshold") ? { trialThreshold: number("threshold") } : {}) }];
  }
  if (kind === "general" && action === "state" && value("state")) {
    const state: Record<string, unknown> = { id: value("state") };
    if (value("template")) state.template = value("template");
    if (value("markerSequence")) state.markerSequence = value("markerSequence");
    if (value("frames") && value("timeTo")) state.time = { frames: number("frames"), to: value("timeTo") };
    if (value("threshold") && value("trialTo")) state.trial = {
      ...(value("trialKind") ? { kind: value("trialKind") } : {}),
      threshold: number("threshold"), to: value("trialTo"),
      ...(value("showCountdown") ? { showCountdown: value("showCountdown") === "true" } : {}),
      ...(value("wince") ? { winceWhenPrevented: value("wince") === "true" } : {}),
    };
    if (value("hpNext")) state.hpNext = value("hpNext");
    if (value("initial")) spec.initial = value("initial");
    if (value("hpEntry") && value("hpRatio")) {
      spec.hpPhases = [{ entry: value("hpEntry"), ratio: number("hpRatio") },
        ...(value("hpEntry3") && value("hpRatio3") ? [{ entry: value("hpEntry3"), ratio: number("hpRatio3") }] : []),
        ...(value("hpEntry4") && value("hpRatio4") ? [{ entry: value("hpEntry4"), ratio: number("hpRatio4") }] : [])];
    }
    spec.states = [state];
  } else if (kind === "general" && action === "remove" && value("state")) {
    spec.removeStates = [value("state")];
  } else if (kind === "general" && action === "borrow" && value("slot") && value("donor") && value("sourceSlot")) {
    spec.actions = [{ slot: number("slot"), sourceEnemyCode: value("donor"), sourceSlot: number("sourceSlot") }];
  }
  const ready = dirty && (phase ? Object.keys(spec).length > 2 : value("sourceEnemyCode"));
  return <section class="boss-block" data-stage-anchor="behavior" tabIndex={-1}>
    <header><h3>Boss 阶段与行为</h3></header>
    {!draft.encounter ? <StageNeedsEncounter /> : <>
      {phase && <p class="small mono">私有 Boss {draft.allocation.boss} · {phase.kind} · Lv{draft.encounter.level}</p>}
      {phase?.states?.length ? <ul class="ability-ops">{phase.states.map((state) =>
        <li key={state} data-stage-key={state}>
          <button type="button" onClick={() => { setAction("state"); setFields({ ...fields, state }); }}>{state}</button>
        </li>)}</ul> : null}
      {phase?.supportedEdits?.length ? <p class="small mono">{phase.supportedEdits.join(" · ")}</p> : null}
      <div class="param-fields">
        <StageField label="Boss 类型" field="kind"><select value={kind} disabled={Boolean(phase)} onChange={(e) => {
          setKind(e.currentTarget.value); setFields({}); setDirty(true);
        }}>
          <option value="general">GeneralBoss</option><option value="standard">StandardBoss</option>
        </select></StageField>
        {!phase && field("sourceEnemyCode", "原生 Boss 来源")}
        {kind === "general" && <StageField label="阶段操作"><select value={action} onChange={(e) => {
          setAction(e.currentTarget.value); setFields(phase ? {} : { sourceEnemyCode: value("sourceEnemyCode") });
        }}>
          <option value="state">新增 / 更新状态</option><option value="remove">删除状态</option><option value="borrow">借招</option>
        </select></StageField>}
        {kind === "standard" ? <>
          {field("state", "原生状态")}{field("form", "形态（可选）", "number")}
          {field("frames", "间隔帧数", "number")}{field("threshold", "试炼阈值", "number")}
        </> : action === "borrow" ? <>
          {field("slot", "目标动作槽", "number")}{field("donor", "来源 Boss")}{field("sourceSlot", "来源动作槽", "number")}
        </> : <>
          {field("state", "状态 ID（组号/状态）")}
          {action === "state" && <>
            {field("template", "原生状态模板（新增时）")}
            {field("initial", "第一组入口")}
            {field("markerSequence", "marker 序列")}
            {field("frames", "定时帧数", "number")}{field("timeTo", "定时跳转目标")}
            {field("trialKind", "试炼类型")}{field("threshold", "试炼阈值", "number")}{field("trialTo", "试炼跳转目标")}
            {field("showCountdown", "显示倒计时（true / false）")}{field("wince", "破试炼硬直（true / false）")}
            {field("hpNext", "HP 跳转目标")}
            {field("hpEntry", "第 2 组 HP 入口")}{field("hpRatio", "第 2 组 HP 比例")}
            {field("hpEntry3", "第 3 组 HP 入口")}{field("hpRatio3", "第 3 组 HP 比例")}
            {field("hpEntry4", "第 4 组 HP 入口")}{field("hpRatio4", "第 4 组 HP 比例")}
          </>}
        </>}
      </div>
      {phase && <p class="small muted">在「遭遇」选择同类型的敌人槽，填入私有 Boss 代码即可挂载。</p>}
      <StageOp {...editor} request={ready ? stageRequest(draft, "stage_phases", spec) : null} onReset={reset} />
    </>}
  </section>;
}
