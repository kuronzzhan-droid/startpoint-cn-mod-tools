import { useEffect, useRef, useState } from "preact/hooks";
import { drafts, onDraftChange } from "../api";
import { AuthoringInput, characterAuthoring, FormalDraft, NewIdentity } from "../characterAuthoringApi";
import { href } from "../router";
import { lazyView } from "../lazyView";
import { Notice } from "./common";
import { Loading } from "./Loading";
import { BaseForm, emptyBase } from "./characterAuthoring/BaseForm";
import { Field } from "./characterAuthoring/Fields";
import { ManaForm } from "./characterAuthoring/ManaForm";
import { MediaForm } from "./characterAuthoring/MediaForm";
import { SkillForm } from "./characterAuthoring/SkillForm";
import "./boss/boss.css";
import "./characterAuthoring/authoring.css";

const VoiceTab = lazyView(() => import("./VoiceTab"), "VoiceTab");
const STEPS = [
  ["identity", "身份"], ["base", "基础与成长"], ["skill", "技能"], ["ability", "词条/队长"],
  ["mana", "玛纳/觉醒"], ["text", "文案"], ["media", "立绘/像素"], ["voice", "语音"],
] as const;
type Step = typeof STEPS[number][0];
type EditProps = { id?: string; initialStep?: string; embedded?: boolean; focusField?: string };

export function authoringHref(id?: string, step?: string) {
  return href({ work: "content", shop: "characters", create: true, id, tab: step });
}
const detailHref = (id: string, tab = "authoring", sub?: string) =>
  href({ work: "content", shop: "characters", id, tab, sub });

export function CharacterCreate(props: EditProps) {
  return props.embedded ? <CharacterAuthoringForm {...props} /> : <section class="page">
    <a class="back" href={href({ work: "content", shop: "characters" })}>← 全部角色</a>
    <div class="page-head"><h1>{props.id ? "继续角色草稿" : "新建角色"}</h1></div>
    <CharacterAuthoringForm {...props} />
  </section>;
}

function CharacterAuthoringForm({ id, initialStep, embedded, focusField }: EditProps) {
  const [step, setStep] = useState<Step>("identity");
  const [identity, setIdentity] = useState<NewIdentity>({ characterId: "", code: "" });
  const [document, setDocument] = useState<FormalDraft | null>(null);
  const [data, setData] = useState<AuthoringInput>({});
  const [busy, setBusy] = useState(false);
  const [mediaBusy, setMediaBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const submitting = useRef(false);
  const loaded = useRef<string | undefined>(undefined);
  const active = STEPS.findIndex(([key]) => key === step);
  const authoring = document?.changeset.characterAuthoring;
  const saved = authoring?.input ?? {};
  const savedProgress = authoring?.progress ?? saved;
  const changes = document?.changeset.changes ?? [];
  const ready = !authoring?.progress && Boolean(saved.base && saved.skill && saved.text);
  const patch = changesSince(saved, data);
  const dirty = Object.keys(changesSince(savedProgress, data)).length > 0;
  const cid = document?.characterId;
  const revision = document?.changeset.revision;

  useEffect(() => {
    setStep(STEPS.find(([key]) => key === initialStep)?.[0] ?? "identity");
  }, [id, initialStep]);

  useEffect(() => {
    if (loaded.current === id) return;
    if (!id) {
      loaded.current = undefined;
      setDocument(null);
      setData({});
      setIdentity({ characterId: "", code: "" });
      return;
    }
    const controller = new AbortController();
    setError("");
    characterAuthoring.reopen(id, controller.signal).then((draft) => {
      if (controller.signal.aborted) return;
      loaded.current = id;
      setIdentity({ characterId: id, code: draft.changeset.code });
      setData(draft.changeset.characterAuthoring?.progress ?? draft.changeset.characterAuthoring?.input ?? {});
      setDocument(draft);
    }, (e: Error) => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [id]);

  useEffect(() => {
    if (!cid) return;
    let active = true;
    let request = 0;
    const off = onDraftChange((changed) => {
      if (changed !== cid || submitting.current) return;
      const generation = ++request;
      characterAuthoring.reopen(cid).then((draft) => {
        if (active && generation === request) setDocument(draft);
      }, (e: Error) => { if (active && generation === request) setError(e.message); });
    });
    return () => { active = false; off(); };
  }, [cid]);

  const set = <K extends keyof AuthoringInput>(key: K, value: AuthoringInput[K]) =>
    setData((prev) => ({ ...prev, [key]: value }));
  const chooseStep = (key: Step) => {
    setStep(key);
    if (cid) location.hash = embedded ? detailHref(cid, "authoring", key) : authoringHref(cid, key);
  };
  const validIdentity = /^[1-9]\d{0,8}$/.test(identity.characterId) && /^[a-z][a-z0-9_]{0,79}$/.test(identity.code);

  const save = async (open = false) => {
    if (submitting.current || mediaBusy) return;
    if (!validIdentity) {
      setStep("identity");
      setError("请先填写正式角色 ID 和代码名。");
      return;
    }
    setError(""); setMessage(""); setBusy(true);
    submitting.current = true;
    try {
      const result = await characterAuthoring.save(identity, patch, revision);
      loaded.current = result.characterId;
      setDocument(result);
      setData(result.changeset.characterAuthoring?.progress ?? result.changeset.characterAuthoring?.input ?? {});
      setMessage(`草稿已保存 · 修订 ${result.changeset.revision}`);
      if (open) location.hash = detailHref(result.characterId, "authoring", step);
      else if (!embedded && !id) location.hash = authoringHref(result.characterId, step);
    } catch (e) { setError((e as Error).message); }
    finally { submitting.current = false; setBusy(false); }
  };

  if (id && cid !== id) return error ? <Notice kind="error">{error}</Notice> : <Loading label="正在读取角色草稿……" />;

  const completed: Record<Step, boolean> = {
    identity: !!cid, base: !!saved.base, skill: !!saved.skill,
    ability: changes.some((c) => c.kind === "ability_edit"), mana: !!saved.mana || !!saved.awakening,
    text: !!saved.text, media: !!saved.portraits || changes.some((c) => c.kind === "pixel_family"),
    voice: changes.some((c) => c.kind === "speech_rows" || c.kind === "voice_line"),
  };
  const editText = data.text ?? { name: "", title: "" };
  return <section class="boss-block clone-wizard character-authoring">
    <ol class="wizard-steps" aria-label="新建角色步骤">
      {STEPS.map(([key, label]) => <li key={key} class={key === step ? "on" : completed[key] ? "done" : ""}>
        <button type="button" class="link" aria-current={key === step ? "step" : undefined} disabled={busy || mediaBusy}
          onClick={() => chooseStep(key)}>{label}{completed[key] ? " ✓" : ""}</button>
      </li>)}
    </ol>
    <fieldset disabled={busy || mediaBusy}>
      <legend>{STEPS[active][1]}</legend>
      {step === "identity" ? <>
        <div class="authoring-fields">
          <Field label="角色 ID" field="identity.id"><input inputMode="numeric" disabled={!!cid}
            value={identity.characterId} onInput={(e) => { setIdentity({ ...identity, characterId: e.currentTarget.value }); setMessage(""); }} /></Field>
          <Field label="代码名" field="identity.code"><input disabled={!!cid} value={identity.code}
            onInput={(e) => { setIdentity({ ...identity, code: e.currentTarget.value }); setMessage(""); }} /></Field>
        </div>
        {!cid ? <button type="button" class="small-btn" disabled={busy || !validIdentity || !drafts.hasToken()} onClick={async () => {
          setBusy(true); setError(""); setMessage("");
          try {
            const result = await characterAuthoring.preview(identity);
            if (result.available) setMessage("身份可用，首次保存时占用。");
            else setError("身份或资源已占用：" + result.reasons.join("；"));
          } catch (e) { setError((e as Error).message); }
          finally { setBusy(false); }
        }}>检查占用</button> : null}
      </> : step === "base" ? <BaseForm value={data.base ?? emptyBase} identity={identity} locked={!validIdentity} focusField={focusField}
        update={(base) => set("base", base)} />
        : step === "skill" ? <SkillForm value={data.skill} update={(skill) => set("skill", skill)} />
        : step === "ability" ? (cid && ready ? <a class="header-btn" href={detailHref(cid, "ability")}>打开词条与队长技编辑器</a>
          : <p class="hint">保存基础与成长、技能和文案后，可用详情页的词条和队长技编辑器。</p>)
        : step === "mana" ? <ManaForm value={data.mana} awakening={data.awakening} cid={identity.characterId}
          setMana={(mana) => set("mana", mana)} setAwakening={(awakening) => set("awakening", awakening)} />
        : step === "text" ? <div class="authoring-fields" data-authoring-field="text">
          <Field label="角色名" field="text.name"><input value={editText.name} onInput={(e) => set("text", { ...editText, name: e.currentTarget.value })} /></Field>
          <Field label="称号" field="text.title"><input value={editText.title} onInput={(e) => set("text", { ...editText, title: e.currentTarget.value })} /></Field>
          <label><input type="checkbox" checked={data.rankText ?? false} onChange={(e) => set("rankText", e.currentTarget.checked)} /> 同步 rank 文案层</label>
          {cid && ready ? <a class="header-btn" href={detailHref(cid, "text")}>打开详细文案与双镜像对照</a> : null}
        </div> : step === "media" ? <MediaForm id={identity.characterId} revision={revision} rarity={saved.base?.identity.rarity}
          value={data.portraits} changes={changes} update={(portraits) => set("portraits", portraits)} onBusy={setMediaBusy} />
        : cid ? <VoiceTab characterId={cid} /> : <p class="hint">保存身份后可登记台词和上传语音。</p>}
    </fieldset>
    {error ? <Notice kind="error">{error}</Notice> : null}
    {authoring?.progressError ? <Notice kind="warn">表单进度已保存，候选待修正：{authoring.progressError}</Notice> : null}
    {message ? <Notice>{message}</Notice> : null}
    <div class="toolbar authoring-actions">
      {active > 0 ? <button type="button" class="small-btn" disabled={busy || mediaBusy} onClick={() => chooseStep(STEPS[active - 1][0])}>上一步</button> : null}
      {active < STEPS.length - 1 ? <button type="button" class="small-btn" disabled={busy || mediaBusy} onClick={() => chooseStep(STEPS[active + 1][0])}>下一步</button> : null}
      <button type="button" class="primary" disabled={busy || mediaBusy || !drafts.hasToken()} onClick={() => void save()}>{busy ? "保存中……" : "保存草稿"}</button>
      {!embedded ? <button type="button" class="small-btn" disabled={busy || mediaBusy || !drafts.hasToken()} onClick={() => void save(true)}>保存并打开详情</button> : null}
      {cid && revision !== undefined ? <button type="button" class="small-btn" disabled={busy || mediaBusy || !drafts.hasToken()}
        onClick={async () => {
          if (!window.confirm(`放弃角色 ${cid} 的草稿并释放身份？`)) return;
          setBusy(true); setError("");
          try {
            await characterAuthoring.discard(cid, revision);
            location.hash = href({ work: "content", shop: "characters" });
          } catch (e) { setError((e as Error).message); }
          finally { setBusy(false); }
        }}>放弃草稿</button> : null}
      {cid ? <span class="small muted">ID {cid} · 修订 {revision}{dirty ? " · 有未保存表单" : ""}</span> : null}
    </div>
  </section>;
}

function changesSince(saved: AuthoringInput, edited: AuthoringInput) {
  const keys = new Set([...Object.keys(saved), ...Object.keys(edited)] as (keyof AuthoringInput)[]);
  return Object.fromEntries([...keys].filter((key) => JSON.stringify(saved[key]) !== JSON.stringify(edited[key]))
    .map((key) => [key, edited[key] ?? null]));
}
