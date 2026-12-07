import { DifficultyField, DifficultyView, Json } from "../../corridorApi";
import { Num, Tag } from "./widgets";

const STATUS = { verified: "已验证", candidate: "候选", unavailable: "不可用" };

function Editor({ field, save }: { field: DifficultyField; save: (value: Json) => void }) {
  if (field.status !== "verified") return <span>{field.value}</span>;
  if (field.kind === "number") {
    return <Num value={Number(field.value)} title={field.label} onChange={save} />;
  }
  return <input type="text" inputMode={field.kind === "wide_integer" ? "numeric" : "decimal"}
    aria-label={field.label} value={String(field.value)}
    onChange={(event) => save(event.currentTarget.value)} />;
}

export function DifficultyFields({ difficulty, onSet }: {
  difficulty: DifficultyView;
  onSet: (field: DifficultyField, value: Json) => void;
}) {
  const groups = new Map<string, DifficultyField[]>();
  for (const field of difficulty.fields) {
    if (!groups.has(field.group)) groups.set(field.group, []);
    groups.get(field.group)!.push(field);
  }
  return <div class="cor-card">
    <h3>难度曲线与无尽</h3>
    <p class="small muted">规则档 {difficulty.profile ?? "待审定"} · 来源字段</p>
    {difficulty.a10_reference?.length ? <p class="small">
      A10 双首领 V7 参考值 {difficulty.a10_reference.map((wave) =>
        `${wave.source_quest_id}（HP ${wave.target_hp} / ATK ${wave.target_atk}）`).join(" → ")}
    </p> : null}
    {difficulty.a10_hp_anchors?.length ? <p class="small">
      A10 双首领缩放 HP 基准 {difficulty.a10_hp_anchors.join(" → ")}
    </p> : null}
    <p class="small">无尽单人 · 每图 {difficulty.endless.floors_per_map} 层 · 每 {difficulty.endless.maps_per_cycle} 图一周期</p>
    {difficulty.endless.theme_pool ? <p class="small">
      主题候选 {difficulty.endless.theme_pool.solo.map(({ id, name }) => name ?? id).join("、") || "空池"}
    </p> : null}
    {difficulty.endless.elite_affixes?.length ? <p class="small">
      精英词缀 {difficulty.endless.elite_affixes.map(({ id, weight_bps }) => `${id}（${weight_bps} 基点）`).join("、")}
    </p> : null}
    {difficulty.endless.cycle_affixes?.length ? <p class="small">
      周期词缀候选 {difficulty.endless.cycle_affixes.filter(({ weight_bps }) => weight_bps > 0)
        .map(({ id }) => id).join("、")}
    </p> : null}
    {[...groups].map(([group, fields]) => <details key={group}>
      <summary>{group}</summary>
      <div class="cor-fields">
        {fields.map((field) => <div key={field.pointer} class="cor-field">
          <span class="label" title={`${field.file ?? ""} ${field.pointer}`}>{field.label}{" "}
            <Tag kind={field.status === "verified" ? "ok" : "warn"} title={field.reason}>{STATUS[field.status]}</Tag>
          </span>
          <Editor field={field} save={(value) => onSet(field, value)} />
        </div>)}
      </div>
    </details>)}
  </div>;
}
