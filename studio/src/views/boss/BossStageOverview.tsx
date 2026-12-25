import { BossTarget, enemyTargetKey } from "./devrunTargets";
// BossDetail first tab「总览」: read-only vertical stage diagram + summary bar.
import { useEffect, useMemo, useState } from "preact/hooks";
import { BehaviorDoc, BossDoc, BossEnemy, StageRead } from "../../bossApi";
import {
  bossQuestOption, devrunApi, formatNumberCompact, onBossClearRateChange,
} from "../../devrunApi";
import { ElementBadge, Notice } from "../common";
import { ENEMY_ELEMENTS, present, questElement } from "./bossModel";
import { StageTab } from "./stageAuthoring";
import { useSection } from "./bossOps";

const cell = (row: string[] | undefined, i: number) => (row && row[i] !== undefined ? row[i] : "");

function enemyDisplayName(e: BossEnemy): string {
  if (e.name) return e.name;
  if (e.table?.endsWith("general_boss.orderedmap") && present(cell(e.row, 3))) return cell(e.row, 3);
  return e.code;
}

function enemyElementName(e: BossEnemy, fallback: string | null): string {
  if (e.table?.endsWith("general_boss.orderedmap") && /^\d+$/.test(e.element ?? "")) {
    const idx = Number(e.element);
    if (idx === 0) return fallback ?? "—";
    return ENEMY_ELEMENTS[idx] ?? fallback ?? "—";
  }
  return fallback ?? "—";
}

const MODE_TEXT: Record<string, string> = { single: "单人", multi: "协力", both: "通用" };

function shortMoveName(path: string): string {
  return path.split("/").pop()?.replace(/^boss_[^$]*\$/, "") ?? path;
}

function triggerSummary(waveIndex: number, behaviorEnemy?: BehaviorDoc["enemies"][number]): string {
  if (!behaviorEnemy || !behaviorEnemy.states?.length) {
    return waveIndex === 0 ? "开战即入场" : `第 ${waveIndex} 波清空后切换`;
  }
  const triggers: string[] = [];
  for (const s of behaviorEnemy.states) {
    const t = s.termination as any;
    const trial = s.trial as any;
    if (Array.isArray(trial) && trial[0] === "DamageCheck" && trial[1]?.percentage) {
      triggers.push(`HP 试炼 ${trial[1].percentage}%`);
    } else if (Array.isArray(t) && t[0] === "TimeElapsed" && Array.isArray(t[1]) && t[1][0] === "Frame") {
      triggers.push(`定时 ${(Number(t[1][1]) / 60).toFixed(1)}s`);
    } else if (t && typeof t === "object" && !Array.isArray(t) && t.kind === "2" && t.value) {
      triggers.push(`定时 ${(Number(t.value) / 60).toFixed(1)}s`);
    }
    if (triggers.length >= 2) break;
  }
  if (triggers.length) return triggers.join(" · ");
  return waveIndex === 0 ? "开战即入场" : `第 ${waveIndex} 波清空后切换`;
}

export function BossStageOverview({
  doc,
  questId,
  rev,
  onJump,
}: {
  doc: BossDoc;
  questId: string;
  rev: string;
  onJump: (tab: "encounter" | "terrain" | "behavior", target: BossTarget) => void;
}) {
  const isBothBoss = doc.routing.kind === "BothBoss";
  const behavior = useSection<BehaviorDoc>(questId, "behavior", rev, !isBothBoss);
  const [clearRate, setClearRate] = useState<number | null>(null);
  const quest = bossQuestOption(doc.quest);
  useEffect(() => {
    let controller: AbortController | undefined;
    setClearRate(null);
    const refresh = () => {
      controller?.abort();
      controller = new AbortController();
      const signal = controller.signal;
      devrunApi.lastSimulate(questId, quest, signal).then((res) => {
        if (!signal.aborted) setClearRate(res.last?.clearRate ?? null);
      }, () => {});
    };
    refresh();
    const unsubscribe = onBossClearRateChange((changed) => { if (changed === questId) refresh(); });
    return () => { controller?.abort(); unsubscribe(); };
  }, [questId, quest.quest_category, quest.quest_id, rev]);

  const element = questElement(doc.quest.fields.recommended_element);
  const phases = useMemo(() => {
    const waveIndices = new Set<number>();
    doc.terrain.waves.forEach((_, idx) => waveIndices.add(idx));
    doc.enemies.forEach((e) => {
      const idx = Number(e.wave);
      if (Number.isFinite(idx) && idx >= 0) waveIndices.add(idx);
    });
    if (waveIndices.size === 0) waveIndices.add(0);
    return [...waveIndices].sort((a, b) => a - b).map((waveIdx) => {
      const wave = doc.terrain.waves[waveIdx];
      const enemies = doc.enemies.filter((e) => Number(e.wave) === waveIdx);
      const behEnemies = (behavior.data?.enemies ?? []).filter((e) => Number(e.wave) === waveIdx);
      const moves = behEnemies.flatMap((be) => [...new Set([
        ...(be.slots ?? []).map((slot) => shortMoveName(slot.program)),
        ...(be.states ?? []).flatMap((state) => [
          ...(state.dsl ?? []).map(shortMoveName), ...(state.name ? [state.name] : []),
        ]),
      ].filter(Boolean))].map((name) => ({ name, enemy: be.enemyCode }))).slice(0, 8);
      return { waveIdx, wave, enemies, behEnemies, moves };
    });
  }, [doc, behavior.data]);

  return (
    <div class="boss-stage-overview">
      {isBothBoss ? (
        <Notice kind="warn">这是五重决战入口（BothBoss 路由），实际战斗阶段在下方指向的隐藏关中。</Notice>
      ) : null}

      <div class="bso-summary" aria-label="关卡汇总">
        <div class="bso-stat">
          <span class="bso-stat-label">总 HP</span>
          <span class="bso-stat-val">
            {doc.total_hp !== undefined ? formatNumberCompact(doc.total_hp)
              : "未知"}
          </span>
        </div>
        <div class="bso-stat">
          <span class="bso-stat-label">阶段数</span>
          <span class="bso-stat-val">{phases.length}</span>
        </div>
        <div class="bso-stat">
          <span class="bso-stat-label">推荐属性</span>
          <span class="bso-stat-val">
            {element ? <><ElementBadge element={element} />{element}</> : "不限定"}
          </span>
        </div>
        <div class="bso-stat">
          <span class="bso-stat-label">上次预演通关率</span>
          <span class="bso-stat-val">
            {clearRate !== null ? `${(clearRate * 100).toFixed(0)}%` : <span class="muted small">未预演</span>}
          </span>
        </div>
      </div>

      <div class="bso-phases" aria-label="阶段结构图">
        {phases.map(({ waveIdx, wave, enemies, behEnemies, moves }) => {
          const waveKey = String(waveIdx);
          const waveTarget = { kind: "wave", wave: waveKey } as const;
          const positions = (wave?.position_names ?? []).map((name) => ({ name, kind: "position" as const, key: name }));
          const objects = (wave?.objects ?? []).flatMap((object, index) => {
            const name = object.name || object.type;
            return name && !positions.some((position) => position.name === name)
              ? [{ name, kind: "object" as const, key: String(index) }] : [];
          });
          const gimmicks = [...positions, ...objects].slice(0, 8);
          return (
            <article class="bso-phase-row" key={waveIdx}>
              <div class="bso-phase-col">
                <button type="button" class="bso-cell-btn" onClick={() => onJump("encounter", waveTarget)}>
                  <span class="bso-phase-head">第 {waveIdx + 1} 阶段</span>
                  <span class="small mono muted">{wave ? `层 ${wave.name}` : `wave ${waveIdx}`}</span>
                  <span class="bso-trigger">{triggerSummary(waveIdx, behEnemies[0])}</span>
                </button>
              </div>

              <div class="bso-phase-col">
                <div class="bso-enemy-list">
                  {enemies.length === 0 ? (
                    <button type="button" class="bso-cell-btn" onClick={() => onJump("encounter", waveTarget)}>
                      <span class="small muted">本阶段无敌人槽位</span>
                    </button>
                  ) : enemies.map((e, i) => {
                    const el = enemyElementName(e, element);
                    return (
                      <button
                        type="button"
                        key={`${e.code}-${e.mode}-${e.slot}-${i}`}
                        class="bso-enemy-card"
                        onClick={() => onJump("encounter", { kind: "enemy", wave: e.wave, key: enemyTargetKey(e) })}
                        title="点击跳到「遭遇」页"
                      >
                        <ElementBadge element={el} />
                        <div class="bso-enemy-main">
                          <span class="bso-enemy-name">{enemyDisplayName(e)}</span>
                          <span class="bso-enemy-meta">
                            <span>{MODE_TEXT[e.mode] ?? e.mode}</span>
                            <span>{e.kind === "boss" ? "Boss" : "杂兵"}</span>
                            <span class="mono">Lv{e.level}</span>
                            {e.max_hp !== undefined ? <span class="mono">HP {formatNumberCompact(e.max_hp)}</span> : null}
                            <span class="mono">{e.code}</span>
                          </span>
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div class="bso-phase-col">
                <button type="button" class="bso-cell-btn" onClick={() => onJump("terrain", waveTarget)}>
                  <span class="small muted">地形 / 机关</span>
                </button>
                <div class="bso-tags">
                  {gimmicks.length ? gimmicks.map((item) => (
                    <button type="button" class="bso-tag mono" key={item.kind + item.key}
                      onClick={() => onJump("terrain", { kind: item.kind, wave: waveKey, key: item.key })}>{item.name}</button>
                  )) : <span class="small muted">{doc.terrain.missing ? "地形缺失" : "默认地形"}</span>}
                </div>
                <button type="button" class="bso-cell-btn" onClick={() => onJump("behavior", {
                  kind: "behavior", wave: waveKey, key: behEnemies[0]?.enemyCode,
                })}><span class="small muted">Boss 行为</span></button>
                <div class="bso-tags">
                  {moves.length ? moves.map(({ name, enemy }) => (
                    <button type="button" class="bso-tag mono" key={enemy + name}
                      onClick={() => onJump("behavior", { kind: "behavior", wave: waveKey, key: enemy })}>{name}</button>
                  )) : <span class="small muted">{behEnemies.length ? "查看状态机 →" : "无 Boss 行为"}</span>}
                </div>
              </div>
            </article>
          );
        })}
      </div>
    </div>
  );
}

export function StageOverview({ draft, onJump }: {
  draft: StageRead; onJump: (tab: Exclude<StageTab, "overview">, key: string) => void;
}) {
  const encounter = draft.encounter;
  const phase = [...draft.checks].reverse().find((check) => check.rule === "boss.stage-phases" && !check.blocking);
  const waves = encounter?.terrain.waves ?? [];
  const element = questElement(String(encounter?.recommendedElement ?? ""));
  const hp = encounter?.enemies.map((enemy) => enemy.max_hp) ?? [];
  const total = hp.length && hp.every((value) => typeof value === "number")
    ? hp.reduce<number>((sum, value) => sum + (value ?? 0), 0) : null;
  return <div class="boss-stage-overview">
    <div class="bso-summary" aria-label="关卡汇总">
      <div class="bso-stat"><span class="bso-stat-label">总 HP</span><span class="bso-stat-val">{total === null ? "—" : formatNumberCompact(total)}</span></div>
      <div class="bso-stat"><span class="bso-stat-label">波次数</span><span class="bso-stat-val">{waves.length}</span></div>
      <div class="bso-stat"><span class="bso-stat-label">推荐属性</span><span class="bso-stat-val">{element ? <><ElementBadge element={element} />{element}</> : "—"}</span></div>
      <div class="bso-stat"><span class="bso-stat-label">上次预演通关率</span><span class="muted small">未预演</span></div>
    </div>
    {!waves.length && <Notice>在「遭遇」选择首波来源。</Notice>}
    <div class="bso-phases" aria-label="阶段结构图">
      {waves.map((wave, index) => {
        const enemies = encounter?.enemies.filter((enemy) => String(enemy.wave) === wave.name) ?? [];
        const privateBoss = enemies.some((enemy) => enemy.code === draft.allocation.boss);
        return <article class="bso-phase-row" key={wave.name}>
          <div class="bso-phase-col"><button class="bso-cell-btn" onClick={() => onJump("encounter", wave.name)}>
            <span class="bso-phase-head">第 {index + 1} 波</span>
            <span class="small muted">{triggerSummary(index)}</span>
          </button></div>
          <div class="bso-phase-col"><div class="bso-enemy-list">{enemies.map((enemy) =>
            <button type="button" class="bso-enemy-card" key={`${enemy.kind}:${enemy.mode}:${enemy.slot}`}
              onClick={() => onJump("encounter", wave.name)}>
              <ElementBadge element={enemyElementName(enemy, element)} />
              <div class="bso-enemy-main">
                <span class="bso-enemy-name">{enemyDisplayName(enemy)}</span>
                <span class="bso-enemy-meta">Lv{enemy.level} · {MODE_TEXT[enemy.mode] ?? enemy.mode}
                  {enemy.max_hp !== undefined ? ` · HP ${formatNumberCompact(enemy.max_hp)}` : ""}</span>
              </div>
            </button>)}</div></div>
          <div class="bso-phase-col">
            <button class="bso-cell-btn" onClick={() => onJump("terrain", wave.name)}>
              <span class="small muted">地形 / 机关</span>
              <span class="small mono">{wave.position_names.join(" · ") || wave.name}</span>
            </button>
            {privateBoss && phase && <button class="bso-cell-btn" onClick={() => onJump("behavior", phase.states?.[0] ?? "")}>
              <span class="small muted">Boss 行为</span>
              <span class="small mono">{phase.states?.join(" · ") || phase.kind}</span>
              {phase.transitions?.map((edge) =>
                <span class="small mono">{edge.from} → {edge.to} · {edge.kind}</span>)}
            </button>}
          </div>
        </article>;
      })}
    </div>
  </div>;
}
