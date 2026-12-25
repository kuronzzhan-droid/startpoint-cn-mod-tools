import { useEffect, useState } from "preact/hooks";
import { StageRead, TerrainLayer, TerrainObject, TerrainPosition } from "../../bossApi";
import { TerrainCanvas } from "./BossTerrain";
import { StageEditorProps, StageField, StageNeedsEncounter, StageOp, StageText } from "./StageForm";
import { stageRequest } from "./stageAuthoring";

type Action = "add" | "update" | "delete";
const coordinateKeys = ["x", "y", "width", "height"] as const;

export function StageTerrain({ draft, locateWave, ...editor }: StageEditorProps & { draft: StageRead; locateWave?: string }) {
  const first = draft.encounter?.terrain.waves[0]?.name ?? "";
  const [wave, setWave] = useState(locateWave && draft.encounter?.terrain.waves.some((item) => item.name === locateWave) ? locateWave : first);
  const waves = draft.encounter?.terrain.waves ?? [];
  useEffect(() => {
    if (locateWave && waves.some((item) => item.name === locateWave)) setWave(locateWave);
  }, [locateWave, waves]);
  const layer = waves.find((item) => item.name === wave);
  return <section class="boss-block" data-stage-anchor="terrain" tabIndex={-1}>
    <header><h3>地形 / 机关</h3></header>
    {layer ? <>
      <p class="small mono">{draft.allocation.terrain}</p>
      <StageField label="地形波次" field="terrain">
        <select value={wave} onChange={(e) => setWave(e.currentTarget.value)}>
          {waves.map((item) => <option key={item.name} value={item.name}>层 {item.name}</option>)}
        </select>
      </StageField>
      <TerrainLayerEditor key={wave} layer={layer} draft={draft} {...editor} />
    </> : <StageNeedsEncounter />}
  </section>;
}

function TerrainLayerEditor({ layer, draft, ...editor }: StageEditorProps & { layer: TerrainLayer; draft: StageRead }) {
  const [kind, setKind] = useState("position");
  const [action, setAction] = useState<Action>("add");
  const [name, setName] = useState("");
  const [objectId, setObjectId] = useState("");
  const [geometry, setGeometry] = useState<Record<string, string>>({});
  const [size, setSize] = useState("small");
  const [availableTime, setAvailableTime] = useState("always");
  const [dirty, setDirty] = useState(false);
  const positions = layer.named_positions;
  const bumpers = layer.objects.filter((object) => /^BUMPER#(SMALL|BIG)_(ALWAYS|USUAL|FEVER)$/i.test(object.type ?? ""));
  const reset = () => {
    setDirty(false); setName(""); setObjectId(""); setGeometry({}); setAction("add");
  };
  function selectPosition(position?: TerrainPosition, point?: { x: number; y: number }) {
    if (!position) return;
    setKind("position"); setAction("update"); setName(position.name);
    setGeometry(Object.fromEntries(coordinateKeys.map((key) => [key, String(
      key === "x" && point ? point.x : key === "y" && point ? point.y : position.rect[key],
    )])));
    setDirty(Boolean(point));
  }
  function selectBumper(object?: TerrainObject) {
    if (!object) return;
    const [tokenSize, tokenTime] = object.type!.split("#")[1].toLowerCase().split("_");
    setKind("bumper"); setAction("update"); setObjectId(String(object.id)); setSize(tokenSize); setAvailableTime(tokenTime);
    setGeometry(Object.fromEntries(coordinateKeys.map((key) => [key, String(object[key] ?? "")])));
    setDirty(false);
  }
  const coords = Object.fromEntries(coordinateKeys.filter((key) => geometry[key]?.trim())
    .map((key) => [key, Number(geometry[key])]));
  const change = { layer: layer.name, action, ...(action !== "delete" ? coords : {}) };
  const spec = kind === "position"
    ? { positions: [{ ...change, name }] }
    : { mechanisms: [{ ...change, ...(action === "add" ? { kind: "BUMPER" } : { objectId: Number(objectId) }),
      ...(action !== "delete" ? { size, availableTime } : {}) }] };
  const ready = dirty && (kind === "position" ? name.trim() : action === "add" || objectId);
  return <>
    <TerrainCanvas layer={layer} selected={kind === "position" ? name : undefined}
      markers={positions.map((position) => ({ name: position.name, rect: position.rect, tone: "pos" }))}
      onSelect={(id) => selectPosition(positions.find((position) => position.name === id))}
      onDrag={(id, x, y) => selectPosition(positions.find((position) => position.name === id), { x, y })} />
    <fieldset class="param-block" data-stage-key="references"><legend>站位与机关</legend>
      <div class="param-fields">
        <StageField label="对象类型">
          <select value={kind} onChange={(e) => { setKind(e.currentTarget.value); reset(); }}>
            <option value="position">命名站位</option><option value="bumper">弹板</option>
          </select>
        </StageField>
        <StageField label="操作">
          <select value={action} onChange={(e) => { setAction(e.currentTarget.value as Action); setDirty(true); }}>
            <option value="add">新增</option><option value="update">更新</option><option value="delete">删除</option>
          </select>
        </StageField>
        {kind === "position" ? action === "add" ?
          <StageText label="站位名称" field="positions" value={name} set={(v) => { setName(v); setDirty(true); }} /> :
          <StageField label="站位名称" field="positions"><select value={name} onChange={(e) => {
            selectPosition(positions.find((item) => item.name === e.currentTarget.value)); setAction(action); setDirty(true);
          }}>
            <option value="">选择站位</option>{positions.map((item) => <option key={item.name}>{item.name}</option>)}
          </select></StageField> : action !== "add" &&
          <StageField label="弹板对象" field="mechanisms"><select value={objectId} onChange={(e) => {
            selectBumper(bumpers.find((item) => String(item.id) === e.currentTarget.value)); setAction(action); setDirty(true);
          }}>
            <option value="">选择弹板</option>{bumpers.map((item) => <option key={item.id} value={item.id}>{item.id} · {item.type}</option>)}
          </select></StageField>}
        {action !== "delete" && coordinateKeys.map((key) =>
          <StageText key={key} label={key} type="number" value={geometry[key] ?? ""}
            set={(v) => { setGeometry({ ...geometry, [key]: v }); setDirty(true); }} />)}
        {kind === "bumper" && action !== "delete" && <>
          <StageField label="弹板尺寸"><select value={size} onChange={(e) => { setSize(e.currentTarget.value); setDirty(true); }}>
            <option value="small">小</option><option value="big">大</option>
          </select></StageField>
          <StageField label="生效时段"><select value={availableTime} onChange={(e) => { setAvailableTime(e.currentTarget.value); setDirty(true); }}>
            <option value="always">全程</option><option value="usual">通常</option><option value="fever">Fever</option>
          </select></StageField>
        </>}
      </div>
    </fieldset>
    <StageOp {...editor} request={ready ? stageRequest(draft, "stage_objects", spec) : null} onReset={reset} />
  </>;
}
