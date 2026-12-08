export const STEPS = [
  ["identity", "身份"], ["base", "基础与成长"], ["skill", "技能"], ["ability", "词条/队长"],
  ["mana", "玛纳/觉醒"], ["text", "文案"], ["media", "立绘/像素"], ["voice", "语音"],
] as const;
export type Step = typeof STEPS[number][0];

export function CharacterSteps({ active, completed, disabled, onSelect }: {
  active: Step; completed: Record<Step, boolean>; disabled: boolean; onSelect: (step: Step) => void;
}) {
  return <nav aria-label="角色草稿步骤">
    <ol class="wizard-steps character-steps">
      {STEPS.map(([key, label], index) => <li key={key} class={key === active ? "on" : completed[key] ? "done" : ""}>
        {index > 0 && <span class="step-separator" aria-hidden="true">›</span>}
        <button type="button" class="link" aria-current={key === active ? "step" : undefined} disabled={disabled}
          onClick={() => onSelect(key)}>{index + 1} {label}{completed[key] ? " ✓" : ""}</button>
      </li>)}
    </ol>
  </nav>;
}
