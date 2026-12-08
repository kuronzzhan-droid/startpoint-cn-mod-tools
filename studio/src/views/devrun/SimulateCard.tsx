// Card B「数值预演」: quest/party/seeds/options form, 4 metric blocks with Δ, stacked damage bars, per-character table.
import { useEffect, useMemo, useRef, useState } from "preact/hooks";
import { api, CharacterSummary } from "../../api";
import { boss, BossListItem } from "../../bossApi";
import {
  aggregateBreakdown, aggregateByCharacter, baselineLabel, BaselineQuest, bossQuestOption, DEFAULT_PRACTICE_QUEST, devBattleSpec, devrunApi,
  DevBattlePartySpec, DevBattleSettings, DevRunCandidateRef, DevRunKind, DevRunPresets, DevRunQuestOption, DevRunStatus,
  formatDelta, formatNumberCompact, formatSecondsMs, pushRecentQuest, readRecentQuests,
  saveBossClearRate, SHARED_BATTLE_NOTICE, SimulationReport,
} from "../../devrunApi";
import { Avatar } from "../common";
import { TeamEditorModal } from "./TeamEditorModal";

const SEED_OPTIONS = [3, 5, 10] as const;

export type PartyPresetMode = "default" | "solo" | "custom";

export function SimulateCard({
  kind,
  subjectId,
  draftRevision,
  candidate,
  baselineQuest,
  status,
  issueCount,
  presets,
  presetError,
  selectedQuest,
  onQuestChange,
  siblingQuests,
  partyMode,
  onPartyModeChange,
  party,
  onPartyChange,
  settings,
  onSettingsChange,
  currentCharacterId,
  formalCharacter,
}: {
  kind: DevRunKind;
  subjectId: string;
  draftRevision: string;
  candidate: DevRunCandidateRef;
  baselineQuest?: BaselineQuest;
  status: DevRunStatus | null;
  issueCount: number;
  presets: DevRunPresets | null;
  presetError: string;
  selectedQuest: DevRunQuestOption;
  onQuestChange: (q: DevRunQuestOption) => void;
  siblingQuests?: DevRunQuestOption[];
  partyMode: PartyPresetMode;
  onPartyModeChange: (m: PartyPresetMode) => void;
  party: DevBattlePartySpec | null;
  onPartyChange: (p: DevBattlePartySpec) => void;
  settings: DevBattleSettings;
  onSettingsChange: (settings: DevBattleSettings) => void;
  currentCharacterId?: string;
  formalCharacter?: boolean;
}) {
  const [comparison, setComparison] = useState<"default" | "draft" | "reference">("default");
  const [frozenHash, setFrozenHash] = useState("");
  const [referenceId, setReferenceId] = useState("");
  const comparisonReady = comparison === "default" || (
    comparison === "draft" ? /^[0-9a-f]{64}$/.test(frozenHash.trim()) : /^[1-9]\d{0,8}$/.test(referenceId.trim())
  );
  const [seeds, setSeeds] = useState<number>(3);
  const [teamModalOpen, setTeamModalOpen] = useState(false);

  const [recentQuests, setRecentQuests] = useState<DevRunQuestOption[]>(() => readRecentQuests());
  const [questSearch, setQuestSearch] = useState("");
  const [allQuests, setAllQuests] = useState<BossListItem[]>([]);
  const [chars, setChars] = useState<CharacterSummary[]>([]);

  const [running, setRunning] = useState(false);
  const [seedStep, setSeedStep] = useState(1);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [report, setReport] = useState<SimulationReport | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const reqIdRef = useRef<string | null>(null);

  useEffect(() => {
    if (kind === "character") {
      boss.list().then((r) => setAllQuests(r.items), () => setAllQuests([]));
    }
    api.characters().then((r) => setChars(r.characters), () => setChars([]));
  }, [kind]);

  useEffect(() => {
    setReport(null);
    setErrorMsg(null);
    setRunning(false);
    setTeamModalOpen(false);
    return () => {
      const requestId = reqIdRef.current;
      reqIdRef.current = null;
      abortRef.current?.abort();
      if (requestId) devrunApi.cancel(requestId).catch(() => {});
    };
  }, [kind, subjectId, draftRevision, candidate.draftHash, baselineQuest?.quest_category, baselineQuest?.quest_id]);

  // Estimate seed progress indicator while wfcheck simulate runs in-process.
  useEffect(() => {
    if (!running) { setSeedStep(1); return; }
    setSeedStep(1);
    const interval = setInterval(() => {
      setSeedStep((s) => (s < seeds ? s + 1 : s));
    }, 2200);
    return () => clearInterval(interval);
  }, [running, seeds]);

  const charById = useMemo(() => new Map(chars.map((c) => [c.id, c])), [chars]);

  const questHits = useMemo(() => {
    const q = questSearch.trim().toLowerCase();
    if (!q) return [];
    const matches = allQuests.filter((item) =>
      !item.bothBoss && (item.id.includes(q) || item.name.toLowerCase().includes(q) || item.selector.toLowerCase().includes(q)),
    );
    return matches.slice(0, 12).map((m) => bossQuestOption(m));
  }, [allQuests, questSearch]);

  const questDropdownItems = useMemo(() => {
    if (kind === "boss") {
      const list = siblingQuests && siblingQuests.length ? siblingQuests : [selectedQuest];
      const hasSelected = list.some((q) => q.quest_category === selectedQuest.quest_category && q.quest_id === selectedQuest.quest_id);
      return hasSelected ? list : [selectedQuest, ...list];
    }
    const items: DevRunQuestOption[] = [DEFAULT_PRACTICE_QUEST];
    for (const r of recentQuests) {
      if (!items.some((x) => x.quest_category === r.quest_category && x.quest_id === r.quest_id)) items.push(r);
    }
    if (!items.some((x) => x.quest_category === selectedQuest.quest_category && x.quest_id === selectedQuest.quest_id)) {
      items.push(selectedQuest);
    }
    return items;
  }, [kind, siblingQuests, recentQuests, selectedQuest]);

  const questKey = (q: DevRunQuestOption) => `${q.quest_category}:${q.quest_id}`;
  const wfAvailable = status ? status.wfcheck.available : true;
  const sharedBattle = selectedQuest.quest_category === 26;

  const runSimulate = () => {
    if (!party || !comparisonReady || sharedBattle || !selectedQuest.quest_id) return;
    const spec = devBattleSpec(selectedQuest, party, settings);

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const requestId = "sim-" + Math.random().toString(16).slice(2, 10);
    reqIdRef.current = requestId;
    setRunning(true);
    setErrorMsg(null);

    if (kind === "character") {
      setRecentQuests(pushRecentQuest(selectedQuest));
    }

    devrunApi.simulate(
      { kind, id: subjectId, ...candidate, spec, seeds, baselineQuest, requestId,
        baselineDraftHash: formalCharacter && comparison === "draft" ? frozenHash.trim() : undefined,
        baselineCharacterId: formalCharacter && comparison === "reference" ? referenceId.trim() : undefined },
      controller.signal,
    ).then(
      (res) => {
        if (reqIdRef.current !== requestId) return;
        reqIdRef.current = null;
        setReport(res);
        setRunning(false);
        if (kind === "boss") {
          saveBossClearRate(subjectId, res.summary?.clearRate ?? null);
        }
      },
      (err: Error) => {
        if (reqIdRef.current !== requestId) return;
        reqIdRef.current = null;
        setRunning(false);
        if (err.name !== "AbortError") setErrorMsg(err.message);
      },
    );
  };

  const cancelSimulate = () => {
    const rid = reqIdRef.current;
    reqIdRef.current = null;
    abortRef.current?.abort();
    if (rid) devrunApi.cancel(rid).catch(() => {});
    setRunning(false);
  };

  const afterBreakdown = useMemo(() => aggregateBreakdown(report?.runs), [report]);
  const baselineRuns = report?.baseline?.kind === "invalid" ? undefined : report?.baseline_runs;
  const beforeBreakdown = useMemo(() => aggregateBreakdown(baselineRuns), [baselineRuns]);
  const charRows = useMemo(() => aggregateByCharacter(report?.runs, baselineRuns), [report, baselineRuns]);

  const cmp = report?.comparison;
  const sum = report?.summary;
  const resultBaseline = report?.baseline;
  const baseline = resultBaseline && "characterId" in resultBaseline ? resultBaseline : undefined;
  const showDelta = baseline?.kind !== "absent";
  const beforeLabel = baseline?.kind === "draft" ? `修订 ${baseline.revision}`
    : baseline?.kind === "reference" && "characterId" in baseline ? `母本 ${baseline.characterId}` : "改前";
  const afterLabel = showDelta ? "改后" : "候选";
  const comparisonLabel = resultBaseline && "questCategory" in resultBaseline ? baselineLabel(resultBaseline) : undefined;

  return (
    <section class="devrun-card" aria-label="数值预演">
      <header class="devrun-card-head">
        <h3>数值预演</h3>
        {report?.cached ? <span class="devrun-chip">缓存</span> : null}
        <span class="spacer" />
        {report?.timing?.total_ms !== undefined ? (
          <span class="small muted mono">{formatSecondsMs(report.timing.total_ms)}</span>
        ) : null}
      </header>

      <div class="devrun-form">
        <div class="devrun-field">
          <label for="devrun-quest">关卡</label>
          <div>
            <select
              id="devrun-quest"
              value={questKey(selectedQuest)}
              onChange={(e) => {
                const val = (e.target as HTMLSelectElement).value;
                const found = questDropdownItems.find((q) => questKey(q) === val);
                if (found) onQuestChange(found);
              }}
            >
              {questDropdownItems.map((q) => (
                <option key={questKey(q)} value={questKey(q)}>
                  {q.name}（{q.quest_id}）
                </option>
              ))}
            </select>
            {kind === "character" ? (
              <div class="devrun-quest-search">
                <input
                  type="text"
                  placeholder="搜索 quest id 或关卡名……"
                  value={questSearch}
                  onInput={(e) => setQuestSearch((e.target as HTMLInputElement).value)}
                />
                {questHits.length > 0 ? (
                  <ul class="devrun-quest-hits">
                    {questHits.map((q) => (
                      <li key={questKey(q)}>
                        <button
                          type="button"
                          onClick={() => {
                            onQuestChange(q);
                            setRecentQuests(pushRecentQuest(q));
                            setQuestSearch("");
                          }}
                        >
                          <span>{q.name}</span>
                          <span class="mono muted">{q.quest_id}</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </div>
            ) : null}
          </div>
        </div>

        <div class="devrun-field">
          <label for="devrun-party">队伍</label>
          <div class="devrun-field-ctrl">
            <select
              id="devrun-party"
              value={partyMode}
              onChange={(e) => {
                const mode = (e.target as HTMLSelectElement).value as PartyPresetMode;
                onPartyModeChange(mode);
                if (mode === "default" && presets) onPartyChange(presets.defaultParty);
                else if (mode === "solo" && presets) onPartyChange(presets.soloParty);
                else if (mode === "custom") setTeamModalOpen(true);
              }}
            >
              <option value="default">
                {kind === "character" ? "当前角色 + 同属性常用队" : "推荐属性常用队"}
              </option>
              {kind === "character" ? <option value="solo">当前角色单人</option> : null}
              <option value="custom">自定义…</option>
            </select>
            {partyMode === "custom" ? (
              <button type="button" class="devrun-text-btn nowrap" onClick={() => setTeamModalOpen(true)}>
                编辑
              </button>
            ) : null}
          </div>
        </div>

        {formalCharacter ? <>
          <div class="devrun-field">
            <label for="character-trial-comparison">对照</label>
            <select id="character-trial-comparison" value={comparison}
              onChange={(e) => setComparison(e.currentTarget.value as typeof comparison)}>
              <option value="default">默认基底</option>
              <option value="draft">同 ID 冻结修订</option>
              <option value="reference">母本</option>
            </select>
          </div>
          {comparison === "draft" ? <div class="devrun-field">
            <label for="character-trial-hash">候选 SHA</label>
            <input id="character-trial-hash" value={frozenHash} onInput={(e) => setFrozenHash(e.currentTarget.value)} />
          </div> : comparison === "reference" ? <div class="devrun-field">
            <label for="character-trial-donor">母本 ID</label>
            <input id="character-trial-donor" inputMode="numeric" value={referenceId} onInput={(e) => setReferenceId(e.currentTarget.value)} />
          </div> : null}
        </> : null}
        <div class="devrun-field">
          <label>种子数</label>
          <div class="segmented" role="group" aria-label="种子数">
            {SEED_OPTIONS.map((n) => (
              <button type="button" key={n} class={seeds === n ? "on" : ""} onClick={() => setSeeds(n)}>
                {n}
              </button>
            ))}
          </div>
        </div>

        <div class="devrun-field">
          <label>选项</label>
          <div class="devrun-inline-opts">
            <label class="check small">
              <input
                type="checkbox"
                checked={settings.auto}
                onChange={(e) => onSettingsChange({ ...settings, auto: e.currentTarget.checked })}
              />
              自动战斗
            </label>
            <label class="small muted" style={{ display: "inline-flex", alignItems: "center", gap: "4px" }}>
              时限
              <input
                type="number"
                min={10}
                max={600}
                value={settings.time_limit_sec}
                onInput={(e) => onSettingsChange({ ...settings, time_limit_sec: Number(e.currentTarget.value) || 180 })}
              />
              秒
            </label>
          </div>
        </div>
      </div>

      <div class="devrun-actions">
        {!running ? (
          <button
            type="button"
            class="primary"
            disabled={!wfAvailable || !party || sharedBattle || !selectedQuest.quest_id || (formalCharacter && !comparisonReady)}
            onClick={runSimulate}
          >
            预演
          </button>
        ) : (
          <>
            <span class="devrun-chip running">
              <span class="loading-ring" aria-hidden="true" /> 第 {seedStep}/{seeds} 种子
            </span>
            <button type="button" onClick={cancelSimulate}>取消</button>
          </>
        )}
        {issueCount > 0 ? <span class="devrun-warn-inline">有校验问题，可能崩溃</span> : null}
      </div>

      {sharedBattle ? <p class="small muted">{SHARED_BATTLE_NOTICE}</p> : null}
      {comparisonLabel ? <p class="small muted">{comparisonLabel}</p> : null}
      {errorMsg || presetError ? <p class="small error-text" role="alert">{errorMsg || presetError}</p> : null}
      {baseline?.kind === "absent" && "characterId" in baseline ? <div class="small muted">当前角色 ID 在基底中缺席</div> : null}
      {formalCharacter && report?.draftHash ? <details class="small">
        <summary>本次候选 SHA（修订 {report.revision}）</summary>
        <code style={{ overflowWrap: "anywhere" }}>{report.draftHash}</code>
      </details> : null}
      {report?.baselineError ? <p class="small error-text" role="alert">{report.baselineError}</p> : null}

      {report && sum ? (
        <>
          <div class="devrun-metrics">
            {(() => {
              const d = formatDelta(cmp?.clearRateDelta, { kind: "pct" });
              return (
                <div class="devrun-metric">
                  <span class="devrun-metric-label">通关率</span>
                  <span class="devrun-metric-val">{(sum.clearRate * 100).toFixed(0)}%</span>
                  {showDelta ? <span class={"devrun-metric-delta tone-" + d.tone}>Δ {d.text}</span> : null}
                </div>
              );
            })()}
            {(() => {
              const d = formatDelta(cmp?.clearTimeMeanDelta, { kind: "ms", lowerIsBetter: true });
              return (
                <div class="devrun-metric">
                  <span class="devrun-metric-label">平均通关时间</span>
                  <span class="devrun-metric-val">{formatSecondsMs(sum.clearTime?.mean)}</span>
                  {showDelta ? <span class={"devrun-metric-delta tone-" + d.tone}>Δ {d.text}</span> : null}
                </div>
              );
            })()}
            {(() => {
              const d = formatDelta(cmp?.totalDamageMeanDelta, {
                kind: "damage", current: sum.totalDamage?.mean, baseline: report.baseline_summary?.totalDamage?.mean,
              });
              return (
                <div class="devrun-metric">
                  <span class="devrun-metric-label">平均总伤害</span>
                  <span class="devrun-metric-val">{formatNumberCompact(sum.totalDamage?.mean)}</span>
                  {showDelta ? <span class={"devrun-metric-delta tone-" + d.tone}>Δ {d.text}</span> : null}
                </div>
              );
            })()}
            {(() => {
              const d = formatDelta(cmp?.deathCountMeanDelta, { kind: "count", lowerIsBetter: true });
              return (
                <div class="devrun-metric">
                  <span class="devrun-metric-label">平均死亡次数</span>
                  <span class="devrun-metric-val">
                    {sum.deathCount?.mean !== null && sum.deathCount?.mean !== undefined
                      ? sum.deathCount.mean.toFixed(1) : "—"}
                  </span>
                  {showDelta ? <span class={"devrun-metric-delta tone-" + d.tone}>Δ {d.text}</span> : null}
                </div>
              );
            })()}
          </div>

          <div class="devrun-bars" aria-label="伤害构成">
            <div class="small muted">伤害构成（悬停看数值与占比）</div>
            {baselineRuns?.length ? (
              <div class="devrun-bar-row">
                <span class="muted">{beforeLabel}</span>
                <div class="devrun-bar-track">
                  {beforeBreakdown.segments.map((seg) => seg.pct > 0 ? (
                    <div
                      key={seg.key}
                      class={"devrun-seg " + seg.key}
                      style={{ width: `${seg.pct}%` }}
                      title={`${beforeLabel} ${seg.label}：${formatNumberCompact(seg.value)}（${seg.pct.toFixed(1)}%）`}
                    />
                  ) : null)}
                </div>
              </div>
            ) : null}
            <div class="devrun-bar-row">
              <span>{afterLabel}</span>
              <div class="devrun-bar-track">
                {afterBreakdown.segments.map((seg) => seg.pct > 0 ? (
                  <div
                    key={seg.key}
                    class={"devrun-seg " + seg.key}
                    style={{ width: `${seg.pct}%` }}
                    title={`${afterLabel} ${seg.label}：${formatNumberCompact(seg.value)}（${seg.pct.toFixed(1)}%）`}
                  />
                ) : null)}
              </div>
            </div>
            <div class="devrun-legend">
              <span><i style={{ background: "#4dabf7" }} />普攻</span>
              <span><i style={{ background: "#e8590c" }} />技能</span>
              <span><i style={{ background: "#fab005" }} />PF</span>
              <span><i style={{ background: "#7950f2" }} />能力</span>
              <span><i style={{ background: "#20c997" }} />协力球</span>
            </div>
          </div>

          {charRows.length > 0 ? (
            <table class="devrun-char-table">
              <thead>
                <tr><th>角色</th><th class="num">总伤</th>{showDelta ? <th class="num">Δ%</th> : null}</tr>
              </thead>
              <tbody>
                {charRows.map((row) => {
                  const info = charById.get(String(row.characterId));
                  const isCurrent = Boolean(currentCharacterId && String(row.characterId) === currentCharacterId);
                  const dTone = row.deltaPct === null || Math.abs(row.deltaPct) < 0.05
                    ? "neutral" : row.deltaPct > 0 ? "good" : "bad";
                  return (
                    <tr key={row.characterId} class={isCurrent ? "devrun-row-current" : ""}>
                      <td>
                        <div class="devrun-char-cell">
                          <Avatar id={String(row.characterId)} element={info?.element ?? "—"} size={22} />
                          <span title={info?.name ?? String(row.characterId)}>{info?.name ?? `#${row.characterId}`}</span>
                        </div>
                      </td>
                      <td class="num mono">{formatNumberCompact(row.meanDamage)}</td>
                      {showDelta ? <td class={"num mono tone-" + dTone}>
                        {row.deltaPct === null ? "—" : `${row.deltaPct > 0 ? "+" : ""}${row.deltaPct.toFixed(1)}%`}
                      </td> : null}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          ) : null}

          <details class="devrun-raw">
            <summary class="small muted">看原始数据</summary>
            <pre class="mono">{JSON.stringify(report, null, 2)}</pre>
          </details>
        </>
      ) : null}

      {teamModalOpen && party ? (
        <TeamEditorModal
          party={party}
          currentCharacterId={currentCharacterId}
          currentLevelCap={presets?.defaultParty.characters[0]?.level}
          onClose={() => setTeamModalOpen(false)}
          onSave={(updated) => {
            onPartyChange(updated);
            onPartyModeChange("custom");
            setTeamModalOpen(false);
          }}
        />
      ) : null}
    </section>
  );
}
