import { useState } from "preact/hooks";
import { StageRead } from "../../bossApi";
import { Notice } from "../common";
import { StageEditorProps, StageField, StageNeedsEncounter, StageOp, StageText } from "./StageForm";
import { stageRequest } from "./stageAuthoring";

type Props = StageEditorProps & { draft: StageRead };

export function StageEntryEditor({ draft, ...editor }: Props) {
  const attached = draft.practice ?? draft.activity;
  const [kind, setKind] = useState(draft.activity ? "advent" : "practice");
  const [parent, setParent] = useState(draft.practice?.spec?.folderId ?? draft.activity?.eventId ?? "");
  const [source, setSource] = useState(draft.practice?.spec?.sourceQuestId ?? draft.activity?.sourceTier ?? "");
  const [name, setName] = useState(draft.practice?.spec?.name ?? draft.activity?.name ?? "");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [openEnded, setOpenEnded] = useState(false);
  const [dirty, setDirty] = useState(false);
  const reset = () => {
    setKind(draft.activity ? "advent" : "practice");
    setParent(draft.practice?.spec?.folderId ?? draft.activity?.eventId ?? "");
    setSource(draft.practice?.spec?.sourceQuestId ?? draft.activity?.sourceTier ?? "");
    setName(draft.practice?.spec?.name ?? draft.activity?.name ?? "");
    setStart(""); setEnd(""); setOpenEnded(false); setDirty(false);
  };
  const practice = kind === "practice";
  const spec = practice ? { folderId: parent.trim(), sourceQuestId: source.trim(), name: name.trim() } :
    { eventId: parent.trim(), sourceTier: source.trim(),
      ...(name.trim() ? { name: name.trim() } : {}),
      ...(start.trim() ? { availableFrom: start.trim() } : {}),
      ...(openEnded ? { availableUntil: null } : end.trim() ? { availableUntil: end.trim() } : {}) };
  return <section class="boss-block" data-stage-anchor="params" tabIndex={-1}>
    <header><h3>单人入口</h3></header>
    {!draft.encounter ? <StageNeedsEncounter /> : draft.encounter.cooperative ? <Notice>协力遭遇只校验与导出。</Notice> : <>
      {attached && <p>当前入口 <span class="mono">{attached.selector}</span> · 类别 {attached.category} · quest {attached.questId}</p>}
      <div class="param-fields">
        <StageField label="入口类型" field="kind"><select value={kind} disabled={Boolean(attached)} onChange={(e) => {
          setKind(e.currentTarget.value); setParent(""); setSource(""); setName(""); setDirty(true);
        }}>
          <option value="practice">现有练习目录</option><option value="advent">现有 Advent 活动</option>
        </select></StageField>
        <StageText label={practice ? "练习目录 ID" : "活动 ID"} field={practice ? "folderId" : "eventId"}
          value={parent} set={(v) => { setParent(v); setDirty(true); }} />
        <StageText label={practice ? "来源练习 quest ID" : "来源难度键"} field={practice ? "sourceQuestId" : "sourceTier"}
          value={source} set={(v) => { setSource(v); setDirty(true); }} />
        <StageText label={practice ? "名称" : "名称（可选）"} field="name" value={name} set={(v) => { setName(v); setDirty(true); }} />
        {!practice && <>
          <StageText label="开放时间（JST，可选）" field="availableFrom" value={start} set={(v) => { setStart(v); setDirty(true); }} />
          <StageText label="结束时间（JST，可选）" field="availableUntil" value={end} set={(v) => { setEnd(v); setDirty(true); }} />
          <label class="check"><input type="checkbox" checked={openEnded} onChange={(e) => { setOpenEnded(e.currentTarget.checked); setDirty(true); }} />不设结束时间</label>
        </>}
      </div>
      <StageOp {...editor} request={dirty && parent.trim() && source.trim() && (!practice || name.trim()) ?
        stageRequest(draft, practice ? "stage_practice" : "stage_activity", spec) : null} onReset={reset} />
    </>}
  </section>;
}

const amounts = [
  ["rankPointReward", "段位经验"], ["characterExpReward", "角色经验"],
  ["manaReward", "玛纳"], ["poolExpReward", "经验池"],
] as const;
const clear = [["clearRewardId", "首通奖励组"], ["sPlusRewardId", "S+ 奖励组"]] as const;

function formatRows(rows?: Record<string, string>) {
  return Object.entries(rows ?? {}).map(([key, value]) => `${key} ${value}`).join("\n");
}

function parseRows(input: string) {
  const entries: Record<string, string> = {};
  for (const line of input.split(/\r?\n/).filter((value) => value.trim())) {
    const match = /^([1-9]\d*)\s+(.+)$/.exec(line);
    if (!match || match[1] in entries) throw new Error("每行填写唯一的叶键，空格后跟原生 CSV。");
    entries[match[1]] = match[2];
  }
  return Object.keys(entries).length ? entries : null;
}

export function StageRewardEditor({ draft, ...editor }: Props) {
  const [score, setScore] = useState(formatRows(draft.rewards.score));
  const [rare, setRare] = useState(formatRows(draft.rewards.rare));
  const [values, setValues] = useState<Record<string, string>>({});
  const [groups, setGroups] = useState(false);
  const problems: string[] = [];
  const spec: Record<string, unknown> = { kind: "advent", questPath: draft.activity?.questPath };
  if (groups) {
    try { spec.score = parseRows(score); spec.rare = parseRows(rare); }
    catch (error) { problems.push((error as Error).message); }
  }
  for (const [key] of clear) {
    if (values[key]?.trim()) spec[key] = values[key].trim() === "-" ? null : values[key].trim();
  }
  for (const [key] of amounts) {
    if (values[key]?.trim()) spec[key] = Number(values[key]);
  }
  const reset = () => {
    setScore(formatRows(draft.rewards.score)); setRare(formatRows(draft.rewards.rare)); setValues({}); setGroups(false);
  };
  return <section class="boss-block" data-stage-anchor="rewards" tabIndex={-1}>
    <header><h3>结算奖励</h3></header>
    {draft.practice ? <Notice>练习入口沿用原生零奖励边界。</Notice> : !draft.activity ?
      <Notice>挂载 Advent 单人入口后可编辑活动奖励。</Notice> : <>
      <p class="small mono">quest {draft.activity.questId} · 私有奖励组 {draft.allocation.reward}</p>
      <div class="param-fields" data-stage-key={draft.activity.questPath?.join("/")}>
        {clear.map(([key, label]) => <StageText key={key} field={key} label={label + "（- 清除）"}
          value={values[key] ?? ""} set={(value) => setValues({ ...values, [key]: value })} />)}
        {amounts.map(([key, label]) => <StageText key={key} field={key} label={label} type="number"
          value={values[key] ?? ""} set={(value) => setValues({ ...values, [key]: value })} />)}
      </div>
      <label class="check"><input type="checkbox" checked={groups} onChange={(e) => setGroups(e.currentTarget.checked)} />编辑私有计分组和稀有池</label>
      <p class="small muted">每行填叶键、一个空格与原生 CSV。清空后写入即移除对应组。</p>
      <StageField label="计分组" field="score"><textarea rows={4} value={score}
        onInput={(e) => { setScore(e.currentTarget.value); setGroups(true); }} /></StageField>
      <StageField label="稀有池" field="rare"><textarea rows={4} value={rare}
        onInput={(e) => { setRare(e.currentTarget.value); setGroups(true); }} /></StageField>
      <StageOp {...editor} request={Object.keys(spec).length > 2 ? stageRequest(draft, "stage_rewards", spec) : null}
        onReset={reset} problems={problems} />
    </>}
  </section>;
}

export function StageShopEditor({ draft, ...editor }: Props) {
  const [action, setAction] = useState("add");
  const [productId, setProduct] = useState("");
  const [row, setRow] = useState("");
  const reset = () => { setAction("add"); setProduct(""); setRow(""); };
  const ready = productId.trim() && (action === "delete" || row.trim());
  return <section class="boss-block" data-stage-anchor="shop" tabIndex={-1}>
    <header><h3>活动商店</h3></header>
    {!draft.activity ? <Notice>商品跟随已挂载活动的现有商店。</Notice> : <>
      <p class="small mono">活动 {draft.activity.eventId} · 分类 {draft.shop?.categoryId ?? "—"}</p>
      {draft.shop?.productIds?.length ? <p class="small mono">商品 {draft.shop.productIds.join("、")}</p> : null}
      <div class="param-fields">
        <StageField label="商品操作" field="products"><select value={action} onChange={(e) => setAction(e.currentTarget.value)}>
          <option value="add">新增</option><option value="edit">更新</option><option value="delete">下架</option>
        </select></StageField>
        <StageText label="商品 ID" value={productId} set={setProduct} />
        {action !== "delete" && <StageText label="商品原生 CSV" value={row} set={setRow} />}
      </div>
      <StageOp {...editor} request={ready ? stageRequest(draft, "stage_shop", {
        kind: "advent", products: [{ action, productId: productId.trim(), ...(action === "delete" ? {} : { row }) }],
      }) : null} onReset={reset} />
    </>}
  </section>;
}
