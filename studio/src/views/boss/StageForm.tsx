import { cloneElement, type VNode } from "preact";
import { useId } from "preact/hooks";
import { StageRequest } from "../../bossApi";
import { Notice } from "../common";
import { OpActions, useBossOp } from "./bossOps";
import { PreviewState } from "./BossParams";

export interface StageEditorProps {
  quest: string;
  onPreview: (preview: PreviewState) => void;
  onWritten: () => void;
}

export function StageOp({ quest, request, onPreview, onWritten, onReset, problems = [] }: StageEditorProps & {
  request: StageRequest | null; onReset: () => void; problems?: string[];
}) {
  const op = useBossOp(quest, request, problems, onPreview, onWritten);
  return <OpActions op={op} problems={problems} onReset={onReset} />;
}

export function StageField({ label, field, children }: { label: string; field?: string; children: VNode<{ "aria-labelledby"?: string }> }) {
  const id = useId();
  return <label class="param-field" data-stage-key={field}>
    <span id={id}>{label}</span>{cloneElement(children, { "aria-labelledby": id })}
  </label>;
}

export function StageText({ label, field, value, set, type = "text", list }: {
  label: string; field?: string; value: string; set: (v: string) => void; type?: string; list?: string;
}) {
  return <StageField label={label} field={field}>
    <input value={value} type={type} list={list} onInput={(e) => set(e.currentTarget.value)} />
  </StageField>;
}

export function StageNeedsEncounter() {
  return <Notice>先在「遭遇」写入首波，再编辑本页。</Notice>;
}
