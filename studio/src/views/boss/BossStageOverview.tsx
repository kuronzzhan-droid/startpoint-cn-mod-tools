// BossDetail first tab「总览」: read-only vertical stage diagram + summary bar.
import { useEffect, useMemo, useState } from "preact/hooks";
import { BehaviorDoc, BossDoc, BossEnemy } from "../../bossApi";
import {
  devrunApi, formatNumberCompact, onBossClearRateChange, readBossClearRate,
} from "../../devrunApi";
import { ElementBadge, Notice } from "../common";
import { ENEMY_ELEMENTS, present, questElement } from "./bossModel";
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

function estimateEnemyHp(e: BossEnemy, doc: BossDoc): { value: number; isBase: boolean } | null {
  const multRaw = e.kind === "boss" ? doc.quest.fields.hp_boss : doc.quest.fields.hp_zako;
  const mult = Number(multRaw);
  const scale = Number.isFinite(mult) && mult > 0 ? mult : 1;
  // boss_level row: c1=curve name, c2=base HP parameter, c3=curve multiplier.
  const levelRow = e.boss_level?.row;
  if (levelRow && levelRow.length >= 3) {
    const base = Number(levelRow[2]);
    const coef = Number(levelRow[3]);
    if (Number.isFinite(base) && base > 0) {
      const c = Number.isFinite(coef) && coef > 0 ? coef : 1;
      return { value: Math.round(base * c * scale), isBase: true };
    }
  }
  const colCandidates = e.kind === "boss" ? [4, 3, 2] : [2, 3, 4];
  for (const idx of colCandidates) {
    const n = Number(cell(e.row, idx));
    if (Number.isFinite(n) && n >= 100) return { value: Math.round(n * scale), isBase: false };
  }
  return null;
}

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
  onJump: (tab: "encounter" | "params" | "terrain" | "behavior") => void;
}) {
  const isBothBoss = doc.routing.kind === "BothBoss";
  const behavior = useSection<BehaviorDoc>(questId, "behavior", rev, !isBothBoss);
  const [clearRate, setClearRate] = useState<number | null>(() => readBossClearRate(questId));

  useEffect(() => {
    setClearRate(readBossClearRate(questId));
    devrunApi.lastSimulate("boss", questId).then(
      (res) => {
        if (typeof res.last?.clearRate === "number") setClearRate(res.last.clearRate);
      },
      () => {},
    );
    return onBossClearRateChange((changed) => {
      if (changed === questId) setClearRate(readBossClearRate(questId));
    });
  }, [questId]);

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
      const moveNames = [...new Set(
        behEnemies.flatMap((be) => [
          ...(be.slots ?? []).map((s) => shortMoveName(s.program)),
          ...(be.states ?? []).flatMap((st) => [
            ...(st.dsl ?? []).map(shortMoveName),
            ...(st.name ? [st.name] : []),
          ]),
        ]).filter(Boolean),
      )].slice(0, 8);
      return { waveIdx, wave, enemies, behEnemies, moveNames };
    });
  }, [doc, behavior.data]);

  const totalHp = useMemo(() => {
    let sum = 0;
    let known = 0;
    let baseOnly = true;
    for (const e of doc.enemies) {
      if (e.mode === "multi") continue; // avoid double-counting single+multi duplicates
      const hp = estimateEnemyHp(e, doc);
      if (hp !== null) {
        sum += hp.value;
        known++;
        if (!hp.isBase) baseOnly = false;
      }
    }
    return known > 0 ? { value: sum, baseOnly } : null;
  }, [doc]);

  return (
    <div class="boss-stage-overview">
      {isBothBoss ? (
        <Notice kind="warn">这是五重决战入口（BothBoss 路由），实际战斗阶段在下方指向的隐藏关中。</Notice>
      ) : null}

      <div class="bso-summary" aria-label="关卡汇总">
        <div class="bso-stat">
          <span class="bso-stat-label">{totalHp?.baseOnly ? "总 HP 系数" : "总 HP"}</span>
          <span class="bso-stat-val">
            {totalHp !== null ? formatNumberCompact(totalHp.value)
              : present(doc.quest.fields.hp_boss) ? `×${doc.quest.fields.hp_boss}` : "—"}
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
        {phases.map(({ waveIdx, wave, enemies, behEnemies, moveNames }) => {
          const gimmicks = wave
            ? [...wave.position_names, ...(wave.objects ?? []).map((o) => o.name || o.type).filter(Boolean)]
            : [];
          const uniqueGimmicks = [...new Set(gimmicks)].slice(0, 8);
          return (
            <article class="bso-phase-row" key={waveIdx}>
              <div class="bso-phase-col">
                <button type="button" class="bso-cell-btn" onClick={() => onJump("params")}>
                  <span class="bso-phase-head">第 {waveIdx + 1} 阶段</span>
                  <span class="small mono muted">{wave ? `层 ${wave.name}` : `wave ${waveIdx}`}</span>
                  <span class="bso-trigger">{triggerSummary(waveIdx, behEnemies[0])}</span>
                </button>
              </div>

              <div class="bso-phase-col">
                <div class="bso-enemy-list">
                  {enemies.length === 0 ? (
                    <button type="button" class="bso-cell-btn" onClick={() => onJump("encounter")}>
                      <span class="small muted">本阶段无敌人槽位</span>
                    </button>
                  ) : enemies.map((e, i) => {
                    const el = enemyElementName(e, element);
                    const hp = estimateEnemyHp(e, doc);
                    return (
                      <button
                        type="button"
                        key={`${e.code}-${e.mode}-${e.slot}-${i}`}
                        class="bso-enemy-card"
                        onClick={() => onJump("encounter")}
                        title="点击跳到「遭遇」页"
                      >
                        <ElementBadge element={el} />
                        <div class="bso-enemy-main">
                          <span class="bso-enemy-name">{enemyDisplayName(e)}</span>
                          <span class="bso-enemy-meta">
                            <span>{MODE_TEXT[e.mode] ?? e.mode}</span>
                            <span>{e.kind === "boss" ? "Boss" : "杂兵"}</span>
                            <span class="mono">Lv{e.level}</span>
                            {hp !== null ? <span class="mono">{hp.isBase ? "HP系数" : "HP"} {formatNumberCompact(hp.value)}</span> : null}
                            <span class="mono">{e.code}</span>
                          </span>
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div class="bso-phase-col">
                <button
                  type="button"
                  class="bso-cell-btn"
                  onClick={() => onJump("terrain")}
                  title="点击跳到「地形」页"
                >
                  <span class="small muted">地形 / 机关</span>
                  <div class="bso-tags">
                    {uniqueGimmicks.length ? uniqueGimmicks.map((g) => (
                      <span class="bso-tag mono" key={g}>{g}</span>
                    )) : <span class="small muted">{doc.terrain.missing ? "地形缺失" : "默认地形"}</span>}
                  </div>
                </button>

                <button
                  type="button"
                  class="bso-cell-btn"
                  onClick={() => onJump("behavior")}
                  title="点击跳到「行为」页"
                >
                  <span class="small muted">Boss 行为</span>
                  <div class="bso-tags">
                    {moveNames.length ? moveNames.map((m) => (
                      <span class="bso-tag mono" key={m}>{m}</span>
                    )) : <span class="small muted">{behEnemies.length ? "查看状态机 →" : "无 Boss 行为"}</span>}
                  </div>
                </button>
              </div>
            </article>
          );
        })}
      </div>
    </div>
  );
}
