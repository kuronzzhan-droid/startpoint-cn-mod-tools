// Card A「校验」: 1.5s debounced auto-validate on draft save + manual full-table check + row jump.
import { useEffect, useRef, useState } from "preact/hooks";
import { onDraftChange } from "../../api";
import {
  devrunApi, DevRunCandidateRef, DevRunKind, DevRunStatus, formatSecondsMs, ValidationIssue, ValidationReport,
} from "../../devrunApi";

const LAYER_LABEL: Record<string, string> = {
  L1: "结构",
  L2: "逻辑",
  L3: "脚本",
};

export function useDevRunValidation(
  kind: DevRunKind, subjectId: string, draftListenKey: string, draftRevision: string, candidate: DevRunCandidateRef = {},
) {
  const [state, setState] = useState<"idle" | "running" | "ok" | "error">("idle");
  const [checked, setChecked] = useState<{ key: string; report: ValidationReport } | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const key = JSON.stringify([kind, subjectId, draftRevision, candidate.revision, candidate.draftHash]);
  const candidateRef = useRef(candidate);
  candidateRef.current = candidate;
  const report = checked?.key === key ? checked.report : null;
  const currentKey = useRef(key);
  currentKey.current = key;
  const seqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const runValidate = async (allTables: boolean, force = false) => {
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = null;
    const seq = ++seqRef.current;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setState("running");
    setErrorMsg(null);
    try {
      const res = await devrunApi.validate({ kind, id: subjectId, ...candidateRef.current, allTables, force },
        controller.signal);
      if (seq !== seqRef.current || key !== currentKey.current || controller.signal.aborted) return;
      setChecked({ key, report: res });
      setState(res.ok && res.issues.length === 0 ? "ok" : "error");
      return res;
    } catch (err) {
      if (seq !== seqRef.current || key !== currentKey.current || controller.signal.aborted) return;
      setErrorMsg(err instanceof Error ? err.message : String(err));
      setChecked(null);
      setState("error");
    }
  };

  const runLatest = useRef(runValidate);
  runLatest.current = runValidate;

  // Reset when switching candidate.
  useEffect(() => {
    abortRef.current?.abort();
    seqRef.current++;
    setState("idle");
    setChecked(null);
    setErrorMsg(null);
  }, [key]);

  // Auto-run 1.5s after draft save (onDraftChange).
  useEffect(() => {
    const unsubscribe = onDraftChange((changed) => {
      if (changed !== draftListenKey) return;
      if (timerRef.current) clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => runLatest.current(false), 1500);
    });
    return () => {
      if (timerRef.current) clearTimeout(timerRef.current);
      unsubscribe();
      abortRef.current?.abort();
    };
  }, [kind, subjectId, draftListenKey]);

  return { state, report, errorMsg, runValidate };
}

export function ValidateCard({ validation, status, onLocateIssue, fullCheck = true, checkedLabel }: {
  validation: ReturnType<typeof useDevRunValidation>;
  fullCheck?: boolean;
  checkedLabel?: string;
  status: DevRunStatus | null;
  onLocateIssue?: (issue: ValidationIssue) => boolean | Promise<boolean>;
}) {
  const { state, report, errorMsg, runValidate } = validation;
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});
  useEffect(() => setExpanded({}), [report]);
  const wfAvailable = status ? status.wfcheck.available : true;
  const issues = report?.issues ?? [];
  const elapsed = report?.timing?.total_ms;

  return (
    <section class="devrun-card" aria-label="校验">
      <header class="devrun-card-head">
        <h3>校验</h3>
        {state === "idle" ? (
          <span class="devrun-chip">未检查</span>
        ) : state === "running" ? (
          <span class="devrun-chip running">
            <span class="loading-ring" aria-hidden="true" /> 检查中
          </span>
        ) : state === "ok" ? (
          <span class="devrun-chip ok">通过</span>
        ) : (
          <span class="devrun-chip error">{issues.length > 0 ? `${issues.length} 个问题` : "检查失败"}</span>
        )}
        <span class="spacer" />
        {elapsed !== undefined ? (
          <span class="small muted mono" title={report?.cached ? "命中缓存" : "wfcheck 总耗时"}>
            {formatSecondsMs(elapsed)}
          </span>
        ) : null}
        <button
          type="button"
          class="devrun-text-btn"
          disabled={!wfAvailable || state === "running"}
          onClick={() => runValidate(false)}
          title="仅检查改动表"
        >
          检查
        </button>
        {fullCheck && <button
          type="button"
          class="devrun-text-btn"
          disabled={!wfAvailable || state === "running"}
          onClick={() => runValidate(true)}
          title="执行 wfcheck --all-tables（全量主表检查）"
        >
          全表检查
        </button>}
      </header>

      {!wfAvailable && status?.wfcheck.error ? (
        <div class="devrun-player-disabled">{status.wfcheck.error}</div>
      ) : null}

      {errorMsg ? <p class="small error-text" style={{ margin: 0 }}>{errorMsg}</p> : null}

      {state === "ok" && report ? (
        <p class="small muted" style={{ margin: 0 }}>
          {checkedLabel ?? `已查 ${report.summary.tables_checked} 表 · ${report.summary.rows_checked} 行`}
          {report.cached ? "（缓存）" : ""}
        </p>
      ) : null}

      {issues.length > 0 ? (
        <ul class="devrun-issues">
          {issues.map((issue, idx) => {
            const isOpen = !!expanded[idx];
            const layerText = LAYER_LABEL[issue.layer] ?? issue.layer;
            return (
              <li class="devrun-issue-item" key={`${issue.table}-${issue.row_key}-${issue.error_code}-${idx}`}>
                <button
                  type="button"
                  class="devrun-issue-btn"
                  onClick={async () => {
                    const jumped = onLocateIssue ? await onLocateIssue(issue) : false;
                    if (!jumped) {
                      setExpanded((prev) => ({ ...prev, [idx]: !prev[idx] }));
                    }
                  }}
                  title={issue.message}
                >
                  <div class="devrun-issue-top">
                    <span class={"devrun-layer " + issue.layer}>{layerText}</span>
                    <span class="mono">{issue.table}</span>
                    {issue.row_key ? <span class="mono muted">{issue.row_key}</span> : null}
                    {issue.column ? <span class="mono muted">{issue.column}</span> : null}
                    <span class="devrun-code mono">{issue.error_code}</span>
                  </div>
                  <div class="devrun-issue-msg" title={issue.message}>{issue.message}</div>
                </button>
                {isOpen ? (
                  <div class="devrun-issue-detail">
                    <div><span class="muted">层级：</span>{issue.layer}（{layerText}）</div>
                    <div><span class="muted">位置：</span><span class="mono">{issue.table} / {issue.row_key || "—"} / {issue.column || "—"}</span></div>
                    <div><span class="muted">错误码：</span><span class="mono">{issue.error_code}</span></div>
                    <div><span class="muted">原文：</span>{issue.message}</div>
                  </div>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : null}
    </section>
  );
}
