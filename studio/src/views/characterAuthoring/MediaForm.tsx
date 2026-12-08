import { useState } from "preact/hooks";
import { characterAuthoring, PortraitInput } from "../../characterAuthoringApi";
import type { DraftChange } from "../../api";
import { Notice } from "../common";
import { Field, NumberInput } from "./Fields";

type Upload = Awaited<ReturnType<typeof characterAuthoring.portrait>>;
const PARTS = ["Sheet PNG", "Atlas", "Frame", "Timeline"];
const FORMS = ["0", "1"];

export function MediaForm({ id, revision, rarity, value, changes, update, onBusy }: {
  id: string; revision?: number; rarity?: number; value?: PortraitInput; changes: DraftChange[];
  update: (value: PortraitInput) => void; onBusy: (busy: boolean) => void;
}) {
  const [layout, setLayout] = useState(value?.layoutCode ?? "");
  const [uploads, setUploads] = useState<Record<string, Upload>>({});
  const [files, setFiles] = useState<Record<string, (File | undefined)[]>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const families = (rarity ?? 0) >= 4 ? ["pixelart", "special"] : ["pixelart"];

  const run = async (action: () => Promise<void>) => {
    if (busy || revision === undefined) return;
    setBusy(true); onBusy(true); setError(""); setMessage("");
    try { await action(); } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); onBusy(false); }
  };

  return <>
    <section class="ability">
      <header><h3>双态立绘</h3></header>
      <div class="authoring-fields">
        <Field label="立绘图集结构参考 code"><input value={layout} onInput={(e) => setLayout(e.currentTarget.value)} /></Field>
        {FORMS.map((form) => <Field key={form} label={form === "0" ? "未进化 PNG" : "进化 PNG"}>
          <input type="file" accept="image/png,.png" disabled={busy || revision === undefined}
            onChange={(e) => {
              const file = e.currentTarget.files?.[0];
              if (file) void run(async () => {
                const result = await characterAuthoring.portrait(id, form, file, revision!);
                setUploads((previous) => ({ ...previous, [form]: result }));
              });
            }} />
        </Field>)}
      </div>
      {FORMS.map((form) => {
        const upload = uploads[form];
        const template = upload?.template ?? value?.templates[form];
        if (!template) return null;
        return <div key={form} class="toolbar">
          <span>{form === "0" ? "未进化" : "进化"} {upload ? upload.size.join(" × ") : "已绑定"}</span>
          {([0, 1] as const).map((i) => <Field key={i} label={i === 0 ? "脸锚 X" : "脸锚 Y"}>
            <NumberInput min={0} value={template.face[i]} update={(n) => {
              if (n === undefined) return;
              const face: [number, number] = [...template.face]; face[i] = n;
              if (upload) setUploads({ ...uploads, [form]: { ...upload, template: { ...template, face } } });
              else if (value) update({ ...value, templates: { ...value.templates, [form]: { ...template, face } } });
            }} />
          </Field>)}
        </div>;
      })}
      <button type="button" class="small-btn" disabled={busy || !layout.trim() ||
        !FORMS.every((form) => uploads[form] || value?.sources[form])} onClick={() => {
        update({ layoutCode: layout.trim(),
          sources: Object.fromEntries(FORMS.map((form) => [form, uploads[form]?.sha256 ?? value!.sources[form]])),
          templates: Object.fromEntries(FORMS.map((form) => [form, uploads[form]?.template ?? value!.templates[form]])) });
        setUploads({});
        setMessage("已关联双态立绘。保存草稿写入本次关联。");
      }}>关联双态立绘</button>
    </section>
    <section class="ability">
      <header><h3>像素整族</h3></header>
      {!rarity ? <p class="hint">保存基础与成长后可导入像素。</p> : null}
      {revision === undefined ? <p class="hint">保存身份后可上传素材。</p> : null}
      {families.map((family) => <fieldset key={family}><legend>{family === "pixelart" ? "普通" : "Special"}</legend>
        <div class="authoring-fields">{PARTS.map((part, index) => <Field label={part} key={part}>
          <input type="file" disabled={busy || revision === undefined || !rarity} onChange={(e) => {
            const next = [...(files[family] ?? [])]; next[index] = e.currentTarget.files?.[0];
            setFiles({ ...files, [family]: next });
          }} />
        </Field>)}</div>
      </fieldset>)}
      <button type="button" class="small-btn" disabled={busy || revision === undefined || !rarity ||
        !families.every((family) => PARTS.every((_, i) => !!files[family]?.[i]))}
        onClick={() => void run(async () => {
          const inputs = Object.fromEntries(families.map((family) => [family, files[family] as File[]]));
          await characterAuthoring.pixels(id, inputs, revision!);
          setMessage("像素资源已写入。保存草稿后用于校验与试战。");
        })}>预检并导入像素</button>
      {changes.filter((c) => c.kind === "pixel_family").map((c) => <p class="small muted" key={c.id}>{c.title}</p>)}
    </section>
    {error ? <Notice kind="error">{error}</Notice> : null}
    {message ? <Notice>{message}</Notice> : null}
  </>;
}
