import { useState } from "preact/hooks";
import type { Row, SrCatalog } from "./sr006Api";
import { input } from "./Sr006Fields";
import { FindingList, useCorridor } from "./widgets";

const CAPACITY_FIELDS = {
  start_slots: "初始容量", use_interval_frames: "使用间隔（帧）", normal_drop_bps: "普通战掉落（基点）",
  pity_step_bps: "保底增幅（基点）", chest_drop_bps: "宝箱掉落（基点）",
};
const integers = /^(0|[1-9][0-9]*)$/;

export function SuppliesPage({ data }: { data: SrCatalog }) {
  const { run, revision, busy } = useCorridor();
  const [values, setValues] = useState(() => Object.fromEntries(Object.keys(CAPACITY_FIELDS)
    .filter((key) => key in data.capacity).map((key) => [key, String(data.capacity[key])])));
  const weights = (data.capacity.weights ?? {}) as Row;
  const [draftWeights, setWeights] = useState(() => Object.fromEntries(
    Object.entries(weights).map(([key, value]) => [key, String(value)]),
  ));
  const [gift, setGift] = useState(data.capacity.gift_enabled === true);
  const valid = [...Object.values(values), ...Object.values(draftWeights)]
    .every((value) => integers.test(value) && Number.isSafeInteger(Number(value)));
  const patch: Row = {};
  for (const [key, value] of Object.entries(values)) if (value !== String(data.capacity[key])) patch[key] = Number(value);
  if ("gift_enabled" in data.capacity && gift !== data.capacity.gift_enabled) patch.gift_enabled = gift;
  if (Object.entries(draftWeights).some(([key, value]) => value !== String(weights[key]))) {
    patch.weights = Object.fromEntries(Object.entries(draftWeights).map(([key, value]) => [key, Number(value)]));
  }
  return <div class="cor-card">
    <h3>补给容量与掉落</h3>
    <div class="cor-form">
      {Object.entries(values).map(([key, value]) => <label key={key}>
        {CAPACITY_FIELDS[key as keyof typeof CAPACITY_FIELDS]} <input type="text" inputMode="numeric" class="num"
          value={value} onInput={(event) => setValues({ ...values, [key]: input(event) })} />
      </label>)}
      {Object.entries(draftWeights).map(([key, value]) => <label key={key}>
        掉落权重 {key} <input type="text" inputMode="numeric" class="num" value={value}
          onInput={(event) => setWeights({ ...draftWeights, [key]: input(event) })} />
      </label>)}
      {"gift_enabled" in data.capacity && <label><input type="checkbox" checked={gift}
        onChange={(event) => setGift(event.currentTarget.checked)} /> 开启赠送</label>}
    </div>
    <button class="primary" disabled={busy || revision !== data.revision || !valid || !Object.keys(patch).length}
      onClick={() => run([{ op: "sr006.capacity", ...patch }], "补给容量与掉落")}>保存</button>
    <FindingList findings={data.findings.filter((item) => item.pointer.includes("/relics_v6/supplies/"))} />
  </div>;
}
