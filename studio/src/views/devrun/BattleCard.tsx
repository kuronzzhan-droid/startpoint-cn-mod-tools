// Card C「游戏内试战」: reuses Card B quest/party, skill_demo + fixed seed toggles, gated PC Player job polling.
import { useEffect, useRef, useState } from "preact/hooks";
import {
  BattleJob, devBattleSpec, devrunApi, DevBattlePartySpec, DevBattleSettings, DevRunCandidateRef, DevRunKind, DevRunQuestOption,
  DevRunStatus, formatNumberCompact, formatSecondsMs, SHARED_BATTLE_NOTICE,
} from "../../devrunApi";

const OUTCOME_LABEL: Record<string, string> = {
  clear: "通关",
  QuestClear: "通关",
  time_limit: "超时",
  TimeOver: "超时",
  abort: "中止",
  GameOver: "失败",
  Annihilated: "全灭",
  exception: "异常",
};

export function BattleCard({
  kind,
  subjectId,
  candidate,
  status,
  issueCount,
  selectedQuest,
  party,
  settings,
  partyLabel,
}: {
  kind: DevRunKind;
  subjectId: string;
  candidate: DevRunCandidateRef;
  status: DevRunStatus | null;
  issueCount: number;
  selectedQuest: DevRunQuestOption;
  party: DevBattlePartySpec | null;
  settings: DevBattleSettings;
  partyLabel: string;
}) {
  const [skillDemo, setSkillDemo] = useState(false);
  const [fixedSeed, setFixedSeed] = useState(false);
  const [job, setJob] = useState<BattleJob | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [launching, setLaunching] = useState(false);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const stopPolling = () => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
  };

  useEffect(() => () => stopPolling(), []);

  useEffect(() => {
    stopPolling();
    setJob(null);
    setErrorMsg(null);
  }, [kind, subjectId]);

  const active = job !== null && (job.status === "queued" || job.status === "starting" || job.status === "running");
  const playerAvailable = status?.player.available ?? false;
  const sharedBattle = selectedQuest.quest_category === 26;

  const startPolling = (jobId: string) => {
    stopPolling();
    pollRef.current = setInterval(() => {
      devrunApi.job(jobId).then(
        (snapshot) => {
          setJob(snapshot);
          if (snapshot.status === "completed" || snapshot.status === "failed" || snapshot.status === "cancelled") {
            stopPolling();
          }
        },
        (err: Error) => {
          setErrorMsg(err.message);
          stopPolling();
        },
      );
    }, 800);
  };

  const launch = () => {
    if (!party || !playerAvailable || launching || active || sharedBattle || !selectedQuest.quest_id) return;
    setLaunching(true);
    setErrorMsg(null);
    setCopied(false);
    const spec = devBattleSpec(selectedQuest, party, settings, {
      seed: fixedSeed ? "dev-fixed-seed-001" : "",
      skill_demo: skillDemo,
    });
    devrunApi.battle({ kind, id: subjectId, ...candidate, spec }).then(
      (created) => {
        setJob(created);
        if (created.status === "queued" || created.status === "starting" || created.status === "running") {
          startPolling(created.id);
        }
      },
      (err: Error) => setErrorMsg(err.message),
    ).finally(() => setLaunching(false));
  };

  const cancel = () => {
    if (!job) return;
    devrunApi.cancel(job.id).catch((err: Error) => setErrorMsg(err.message));
  };

  const copyStack = () => {
    const stack = job?.exception || job?.result?.exception || job?.error || "";
    if (!stack) return;
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(stack).then(() => setCopied(true), () => setCopied(false));
    }
  };

  const result = job?.result;
  const exceptionText = job?.exception || result?.exception || null;
  const outcomeText = result ? (OUTCOME_LABEL[result.outcome] ?? (result.clear ? "通关" : result.outcome)) : "异常";

  return (
    <section class="devrun-card" aria-label="游戏内试战">
      <header class="devrun-card-head">
        <h3>游戏内试战</h3>
        {job ? (
          <span class={"devrun-chip " + (job.status === "completed" ? "ok" : job.status === "failed" ? "error" : active ? "running" : "")}>
            {active ? <span class="loading-ring" aria-hidden="true" /> : null}
            {job.status === "queued" ? "排队中" : job.status === "starting" ? "启动中" : job.status === "running" ? "战斗中" : job.status === "completed" ? "完成" : job.status === "cancelled" ? "已取消" : "失败"}
          </span>
        ) : null}
      </header>
      {job?.revision != null && job.revision !== candidate.revision
        ? <div class="small muted">试战使用草稿修订 {job.revision}</div> : null}

      <div class="small muted">
        复用上方关卡与队伍：<strong>{selectedQuest.name}</strong> · {partyLabel}
      </div>

      <div class="devrun-inline-opts">
        <label class="check small" title="技能条无限、敌人不死">
          <input
            type="checkbox"
            checked={skillDemo}
            onChange={(e) => setSkillDemo((e.target as HTMLInputElement).checked)}
          />
          技能演示
        </label>
        <label class="check small" title="默认关 = 随机种子">
          <input
            type="checkbox"
            checked={fixedSeed}
            onChange={(e) => setFixedSeed((e.target as HTMLInputElement).checked)}
          />
          固定种子
        </label>
      </div>

      <div class="devrun-actions">
        <button
          type="button"
          class="primary"
          disabled={!playerAvailable || !party || launching || active || sharedBattle || !selectedQuest.quest_id}
          onClick={launch}
        >
          在游戏里试战
        </button>
        {active ? <button type="button" onClick={cancel}>取消</button> : null}
        {issueCount > 0 ? <span class="devrun-warn-inline">有校验问题，可能崩溃</span> : null}
      </div>

      {sharedBattle ? <p class="small muted">{SHARED_BATTLE_NOTICE}</p> : null}
      {status && !playerAvailable ? (
        <div class="devrun-player-disabled">
          <div>{status.player.error || status.player.hint}</div>
          <div class="mono small muted">
            {status.player.configKey === "devrun.player_exe" && status.player.path
              ? `路径：${status.player.path}` : `配置项：${status.player.configKey}`}
          </div>
        </div>
      ) : null}

      {errorMsg ? <p class="small error-text" style={{ margin: 0 }}>{errorMsg}</p> : null}

      {job?.revision != null ? <span class="small muted">试战修订 {job.revision}</span> : null}
      {job && active ? (
        <div class="devrun-status-line">
          <span class="loading-ring" aria-hidden="true" />
          <span>{job.stageLabel}</span>
        </div>
      ) : null}

      {job && !active && result ? (
        <div class="devrun-battle-result">
          <div class="devrun-metric">
            <span class="devrun-metric-label">结果</span>
            <span class={"devrun-metric-val " + (result.clear ? "tone-good" : "tone-bad")} style={{ fontSize: "16px" }}>
              {outcomeText}
            </span>
          </div>
          <div class="devrun-metric">
            <span class="devrun-metric-label">通关时间</span>
            <span class="devrun-metric-val" style={{ fontSize: "16px" }}>{formatSecondsMs(result.clearTime)}</span>
          </div>
          <div class="devrun-metric">
            <span class="devrun-metric-label">总伤</span>
            <span class="devrun-metric-val" style={{ fontSize: "16px" }}>{formatNumberCompact(result.totalDamage)}</span>
          </div>
          <div class="devrun-metric">
            <span class="devrun-metric-label">死亡次数</span>
            <span class="devrun-metric-val" style={{ fontSize: "16px" }}>{result.characterDeathCount ?? 0}</span>
          </div>
        </div>
      ) : null}

      {job && !active && (exceptionText || job.status === "failed") ? (
        <div class="devrun-exc-box">
          <div class="devrun-exc-head mono">
            {String(exceptionText || job.error || "试战失败").split(/\r?\n/)[0]}
          </div>
          {exceptionText ? (
            <div>
              <button type="button" onClick={copyStack}>{copied ? "已复制堆栈" : "复制堆栈"}</button>
            </div>
          ) : null}
        </div>
      ) : null}

      <p class="devrun-foot-note">试战窗口是独立的开发模式窗口，不能联机，关掉即结束。</p>
    </section>
  );
}
