import { useEffect, useRef, useState } from "preact/hooks";
import { CorridorBattleJob, CorridorTicket, corridorWorkflow } from "../../corridorApi";
import { DevRunDockFrame } from "../devrun/DevRunDock";
import { ExportCard } from "../devrun/ExportCard";
import { ValidateCard } from "../devrun/ValidateCard";
import { CorridorValidationReport, findingLink, validationCardReport } from "./workflow";

const errorText = (error: unknown) => error instanceof Error ? error.message : String(error);

export function CorridorDock({ revision, ticket, drawer, onLocate }: {
  revision: number; ticket: CorridorTicket | null; drawer: boolean; onLocate: (href: string) => void;
}) {
  const [state, setState] = useState<"idle" | "running" | "ok" | "error">("idle");
  const [report, setReport] = useState<CorridorValidationReport | null>(null);
  const [errorMsg, setError] = useState<string | null>(null);
  const pending = useRef<AbortController | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  async function runValidate(_allTables = false, _force = false) {
    if (timer.current) clearTimeout(timer.current);
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setState("running");
    setError(null);
    const start = performance.now();
    try {
      const result = await corridorWorkflow.validate(revision, controller.signal);
      if (controller.signal.aborted) return;
      if (result.revision !== revision) throw new Error("草稿修订已变化，请刷新后重新校验");
      const next = validationCardReport(result, performance.now() - start);
      setReport(next);
      setState(next.ok ? "ok" : "error");
      return next;
    } catch (error) {
      if (!controller.signal.aborted) {
        setReport(null);
        setState("error");
        setError(errorText(error));
      }
    }
  }

  useEffect(() => {
    setReport(null);
    setError(null);
    setState("idle");
    timer.current = setTimeout(() => { void runValidate(); }, 1500);
    return () => {
      if (timer.current) clearTimeout(timer.current);
      pending.current?.abort();
    };
  }, [revision]);

  return <DevRunDockFrame inDrawer={drawer}>
    <ValidateCard validation={{ state, report, errorMsg, runValidate }} status={null} fullCheck={false}
      checkedLabel="已检查回廊草稿"
      onLocateIssue={issue => {
        const index = report?.issues.indexOf(issue) ?? -1;
        const finding = report?.findings[index];
        const href = finding && findingLink(finding);
        if (!href) return false;
        onLocate(href);
        return true;
      }} />
    <NodeBattle revision={revision} ticket={ticket} />
    <ExportCard key={revision} validate={runValidate} validating={state === "running"}
      hasIssues={!!report?.issues.length}
      exportValidated={async (validated, signal) => {
        const checked = validated as CorridorValidationReport | undefined;
        if (!checked?.inputDigest || checked.revision !== revision) {
          throw new Error("请先取得当前修订的校验结果");
        }
        return corridorWorkflow.export(revision, checked.inputDigest, signal);
      }} />
  </DevRunDockFrame>;
}

const active = (job: CorridorBattleJob | null) => job && ["queued", "starting", "running"].includes(job.status);

function NodeBattle({ revision, ticket }: { revision: number; ticket: CorridorTicket | null }) {
  const [capability, setCapability] = useState<Awaited<ReturnType<typeof corridorWorkflow.capability>> | null>(null);
  const [job, setJob] = useState<CorridorBattleJob | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let mounted = true;
    corridorWorkflow.capability().then(value => { if (mounted) setCapability(value); },
      error => { if (mounted) setError(errorText(error)); });
    return () => { mounted = false; };
  }, [revision]);
  useEffect(() => {
    if (!job || !active(job)) return;
    let mounted = true;
    const timer = setTimeout(() => {
      corridorWorkflow.job(job.id).then(value => { if (mounted) setJob(value); },
        error => { if (mounted) setError(errorText(error)); });
    }, 1000);
    return () => { mounted = false; clearTimeout(timer); };
  }, [job]);

  const selected = ticket?.revision === revision ? ticket : null;
  async function start() {
    if (!selected) return;
    setBusy(true);
    setError("");
    try { setJob(await corridorWorkflow.battle(selected)); }
    catch (error) { setError(errorText(error)); }
    finally { setBusy(false); }
  }

  return <section class="devrun-card" aria-label="游戏内试战">
    <header class="devrun-card-head"><h3>游戏内试战</h3></header>
    {selected ? <p class="small">草稿节点 {selected.nodeId} · 种子 {selected.seed}</p>
      : <p class="small muted">从当前修订的跑局结果选择草稿战斗节点。</p>}
    {capability?.available === false && <div class="devrun-player-disabled" role="status">
      {capability.reason ?? "回廊战斗票据能力未通过"}</div>}
    <button type="button" disabled={!capability?.available || !selected || busy || !!active(job)}
      onClick={() => void start()}>在游戏里试战</button>
    {job && <p class="small" role="status">{job.stageLabel}</p>}
    {job && active(job) && <button type="button" onClick={() => {
      corridorWorkflow.cancel(job.id).then(setJob, error => setError(errorText(error)));
    }}>取消</button>}
    {job?.result && <pre class="cor-pre">{JSON.stringify(job.result, null, 2)}</pre>}
    {(error || job?.error || job?.exception) && <p role="alert" class="error-text small">
      {error || job?.error || job?.exception}
    </p>}
  </section>;
}
