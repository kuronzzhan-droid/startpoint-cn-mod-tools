import { useState } from "preact/hooks";
import { BattleSource, RunReport, RunSide, SeedRun } from "../../runSimulationApi";
import { Notice } from "../common";
import { Tag } from "./widgets";

export const sourceLabels: Record<BattleSource, string> = { script: "脚本结算", real: "实战回执" };
const sides: RunSide[] = ["baseline", "draft"];
const sideLabel = { baseline: "基线", draft: "草稿" };
const stops: Record<string, string> = {
  run_end: "结算", act_end: "当前幕结束", step_budget: "达到步数上限", rule_rejected: "规则拒绝",
  choices_exhausted: "选项耗尽", battle_adapter_required: "等待实战回执", no_action: "无可用动作",
  rule_state_missing: "缺少规则状态",
};
const validation: Record<string, string> = {
  passed: "Unity 表与 DSL 已校验", blocked: "Unity 表或 DSL 阻断",
  unchanged: "Unity 表与 DSL 无改动", not_projected: "待接入 Unity 表与 DSL 投影",
};
const rate = (value: number | null) => value === null ? "?" : `${(value * 100).toFixed(1)}%`;

export function RunResults({ report, onSelectTicket }: {
  report: RunReport;
  onSelectTicket?: (seed: number, row: SeedRun["battles"][number]) => void;
}) {
  const [seed, setSeed] = useState<number | null>(null);
  const pair = report.pairs.find(item => item.seed === seed) ?? report.pairs[0];
  return <div class="cor-card">
    <h3>配对结果 <Tag>{sourceLabels[report.battle_source]}</Tag></h3>
    <Notice kind={report.unity_validation.status === "blocked" ? "error" : "info"}>
      {validation[report.unity_validation.status]}
    </Notice>
    {Boolean(report.unity_validation.issues?.length) &&
      <pre class="cor-pre">{JSON.stringify(report.unity_validation.issues, null, 2)}</pre>}
    {pair && <>
      <table class="cor-table"><thead><tr><th>版本</th><th>回廊通关率</th><th>选项被拒</th></tr></thead>
        <tbody>{sides.map(side => <tr key={side}><td>{sideLabel[side]}</td>
          <td>{rate(report.summary[side].clear_rate)}</td><td>{report.summary[side].options_rejected}</td>
        </tr>)}</tbody></table>
      <div class="cor-toolbar"><label>种子 <select value={pair.seed} onChange={e => setSeed(Number(e.currentTarget.value))}>
        {report.pairs.map(item => <option key={item.seed} value={item.seed}>{item.seed}</option>)}
      </select></label>
        {pair.first_difference ? <span>首个差异 {pair.first_difference.pointer}</span> : <span>该种子两侧一致</span>}
      </div>
      {pair.first_difference && <pre class="cor-pre">{JSON.stringify({
        基线: pair.first_difference.baseline, 草稿: pair.first_difference.draft,
      }, null, 2)}</pre>}
      {sides.map(side => {
        const run = pair[side], summary = report.summary[side];
        return <details key={side}>
          <summary>{sideLabel[side]} · {run.floor} 层 · {stops[run.stop] ?? run.stop}</summary>
          {summary.real_battle_statistics && <p>实战 {summary.real_battle_statistics.count} 场 ·
            战斗胜率 {rate(summary.real_battle_statistics.clear_rate)}</p>}
          <p>路径 {run.path.map(node => node.node_id).join(" → ")}</p>
          <details><summary>金币和资源曲线</summary>
            <table class="cor-table"><thead><tr><th>步</th><th>图 / 层</th><th>金币</th><th>生命</th>
              <th>队伍</th><th>遗物</th><th>补给</th></tr></thead>
              <tbody>{run.economy.map(row => <tr key={row.step}><td>{row.step}</td>
                <td>{row.map_number} / {row.floor}</td><td>{row.gold}</td><td>{row.lives} / {row.max_lives}</td>
                <td>{row.roster}</td><td>{row.relics}</td><td>{row.supplies}</td></tr>)}</tbody></table>
          </details>
          <details><summary>池和主题频率（全部种子）</summary>
            <pre class="cor-pre">{JSON.stringify({ 卡池: summary.pool_frequency, 主题: summary.theme_frequency }, null, 2)}</pre>
          </details>
          <details><summary>选项拒绝 {run.rejections.length} · 战斗票据 {run.battles.length}</summary>
            <ul>{run.rejections.map(row => <li key={row.step}>{row.step} · {row.op} · {row.error}</li>)}</ul>
            <ul>{run.battles.map(row => <li key={row.sha256}>{row.node_id} · {row.source ? sourceLabels[row.source] : stops.battle_adapter_required} ·
              <code title={row.sha256}>{row.sha256.slice(0, 12)}</code>
              {side === "draft" && onSelectTicket && <button type="button"
                onClick={() => onSelectTicket(pair.seed, row)}>选此节点试战</button>}
              {row.statistics && <span> · {row.statistics.clear ? "胜利" : "失败"}
                {row.statistics.elapsed_ms !== undefined && ` / ${row.statistics.elapsed_ms} ms`}
                {row.statistics.logical_damage !== undefined && ` / 伤害 ${row.statistics.logical_damage}`}</span>}
            </li>)}</ul>
          </details>
        </details>;
      })}
    </>}
  </div>;
}
