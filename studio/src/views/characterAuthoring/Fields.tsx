import type { ComponentChildren } from "preact";

export function Field({ label, field, children }: { label: string; field?: string; children: ComponentChildren }) {
  return <label class="authoring-field" data-authoring-field={field}>{label}{children}</label>;
}

export function NumberInput({ value, update, label, min }: {
  value?: number; update: (n: number | undefined) => void; label?: string; min?: number;
}) {
  return <input type="number" aria-label={label} min={min} step="1" value={Number.isFinite(value) ? value : ""}
    onInput={(e) => update(e.currentTarget.value === "" ? undefined : e.currentTarget.valueAsNumber)} />;
}

export function SelectField({ label, field, options, value, update }: {
  label: string; field?: string; options: Record<string, string>; value: string; update: (value: string) => void;
}) {
  return <Field label={label} field={field}><select aria-label={label} value={value} onChange={(e) => update(e.currentTarget.value)}>
    <option value="">请选择</option>
    {Object.entries(options).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
  </select></Field>;
}

export function JsonField({ label, field, value, update }: {
  label: string; field?: string; value: string; update: (value: string) => void;
}) {
  return <Field label={label} field={field}>
    <textarea class="mono" rows={8} value={value} onInput={(e) => update(e.currentTarget.value)} spellcheck={false} />
  </Field>;
}
