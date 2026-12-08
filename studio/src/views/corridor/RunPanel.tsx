import { useEffect, useState } from "preact/hooks";
import type { CorridorTicket, Json } from "../../corridorApi";
import { BattleSource, RunJob, simulateRun } from "../../runSimulationApi";
import { Notice } from "../common";
import { RunResults, sourceLabels } from "./RunResults";
import { useCorridor } from "./widgets";

const active = (job: RunJob | null) => job !== null && ["queued", "running", "cancelling"].includes(job.status);
const statuses: Record<RunJob["status"], string> = {
  queued: "等待执行", running: "跑局中", cancelling: "正在取消", cancelled: "已取消", completed: "已完成", failed: "失败",
};

export function RunPanel({ onSelectTicket }: { onSelectTicket: (ticket: CorridorTicket) => void }) {
  const { revision } = useCorridor();
  const [capability, setCapability] = useState<Awaited<ReturnType<typeof simulateRun.status>> | null>(null);
  const [job, setJob] = useState<RunJob | null>(null);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [seeds, setSeeds] = useState(() => Array.from({ length: 20 }, (_, i) => i).join(", "));
  const [path, setPath] = useState("");
  const [party, setParty] = useState("");
  const [ascension, setAscension] = useState(0);
  const [entry, setEntry] = useState("main");
  const [element, setElement] = useState("fixed");
  const [stop, setStop] = useState("act_end");
  const [budget, setBudget] = useState(400);
  const [mode, setMode] = useState<BattleSource>("script");
  useEffect(() => {
    const controller = new AbortController();
    simulateRun.status().then(async value => {
      if (controller.signal.aborted) return;
      setCapability(value);
      if (value.job_id) setJob(await simulateRun.job(value.job_id, controller.signal));
    }).catch((e: Error) => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, []);
  useEffect(() => {
    if (!job || !active(job)) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      simulateRun.job(job.id, controller.signal).then(setJob, (e: Error) => {
        if (!controller.signal.aborted) {
          setError(e.message);
          setJob(value => value && { ...value });
        }
      });
    }, 1000);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [job]);

  const start = async () => {
    setSending(true);
    setError("");
    try {
      const seedList = seeds.split(/[,，]/).map(value => value.trim());
      if (seedList.some(value => !/^\d+$/.test(value))) throw new Error("种子需用逗号分隔，每项为无符号整数。");
      const request: Record<string, Json> = {
        revision, seeds: seedList.map(Number), strategy: "fixed", ascension, entry_mode: entry,
        element_mode: element, stop_at: stop, max_steps: budget, battle_mode: mode,
        path: path.trim() ? JSON.parse(path) : [], party: party.trim() ? JSON.parse(party) : null,
      };
      setJob(await simulateRun.start(request));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSending(false);
    }
  };
  const cancel = async () => {
    if (!job) return;
    try { setJob(await simulateRun.cancel(job.id)); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  };

  return <div class="cor">
    <div class="cor-card">
      <h3>跑局</h3>
      {error && <Notice kind="error">{error}</Notice>}
      {capability && !capability.available && <Notice kind="warn">等待接入审定规则目标。</Notice>}
      <form onSubmit={e => { e.preventDefault(); void start(); }}>
        <div class="cor-toolbar">
          <label>进阶 <input type="number" min={0} max={10} required value={ascension}
            onInput={e => setAscension(e.currentTarget.valueAsNumber)} /></label>
          <label>入口 <select value={entry} onChange={e => {
            setEntry(e.currentTarget.value);
            if (e.currentTarget.value === "endless") setAscension(10);
          }}><option value="main">主线</option><option value="endless">无尽</option></select></label>
          <label>属性 <select value={element} onChange={e => setElement(e.currentTarget.value)}>
            <option value="fixed">单属性</option><option value="all">全属性</option></select></label>
          <label>终止 <select value={stop} onChange={e => setStop(e.currentTarget.value)}>
            <option value="act_end">当前幕结束</option><option value="run_end">整局结算</option></select></label>
          <label>步数上限 <input type="number" min={1} max={400} required value={budget}
            onInput={e => setBudget(e.currentTarget.valueAsNumber)} /></label>
          <label>战斗来源 <select value={mode} onChange={e => setMode(e.currentTarget.value as BattleSource)}>
            {(capability?.battle_modes ?? ["script"]).map(value =>
              <option key={value} value={value}>{sourceLabels[value as BattleSource]}</option>)}</select></label>
        </div>
        <div class="cor-fields">
          <label class="cor-field"><span class="label">种子</span>
            <input value={seeds} onInput={e => setSeeds(e.currentTarget.value)} required /></label>
          <label class="cor-field"><span class="label">手写路径</span>
            <textarea rows={2} value={path} onInput={e => setPath(e.currentTarget.value)}
              placeholder={'[{"at":5,"op":"move","body":{"node_id":11}}]'} /></label>
          <label class="cor-field"><span class="label">队伍</span>
            <textarea rows={2} value={party} onInput={e => setParty(e.currentTarget.value)}
              placeholder="留空使用开局队伍，或输入 main、unison、weapons、souls，每项三格" /></label>
        </div>
        <div class="cor-toolbar">
          <button disabled={!capability?.available || sending || active(job)}>比较基线和草稿</button>
          {active(job) && <button type="button" disabled={job?.status === "cancelling"} onClick={() => void cancel()}>取消</button>}
          {job && <span role="status">{statuses[job.status]} · revision {job.revision}{job.cached && " · 缓存"}</span>}
        </div>
      </form>
      {job?.error && <Notice kind="error">{[job.error.code, job.error.path, job.error.message].filter(Boolean).join(" · ")}</Notice>}
    </div>
    {job?.result && <RunResults report={job.result} onSelectTicket={job.revision === revision
      ? (seed, row) => onSelectTicket({
        jobId: job.id, seed, ticketSha256: row.sha256, nodeId: row.node_id, revision,
      })
      : undefined} />}
  </div>;
}
