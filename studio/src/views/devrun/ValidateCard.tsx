// Card A「校验」: 1.5s debounced auto-validate on draft save + manual full-table check + row jump.
import { useEffect, useRef, useState } from "preact/hooks";
import { onDraftChange } from "../../api";
import {
  devrunApi, DevRunKind, DevRunStatus, formatSecondsMs, ValidationIssue, ValidationReport,
} from "../../devrunApi";

const LAYER_LABEL: Record<string, string> = {
  L1: "结构",
  L2: "逻辑",
  L3: "脚本",
};

export function ValidateCard({
  kind,
  subjectId,
  draftListenKey,
  status,
  onIssueCountChange,
  onLocateIssue,
}: {
  kind: DevRunKind;
  subjectId: string;
  draftListenKey: string;
  status: DevRunStatus | null;
  onIssueCountChange: (count: number) => void;
  onLocateIssue?: (issue: ValidationIssue) => boolean;
}) {
  const [state, setState] = useState<"idle" | "running" | "ok" | "error">("idle");
  const [report, setReport] = useState<ValidationReport | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});
  const seqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const wfAvailable = status ? status.wfcheck.available : true;

  const runValidate = (allTables: boolean) => {
    const seq = ++seqRef.current;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setState("running");
    setErrorMsg(null);
    devrunApi.validate({ kind, id: subjectId, allTables }, controller.signal).then(
      (res) => {
        if (seq !== seqRef.current) return;
        setReport(res);
        const count = res.issues?.length ?? 0;
        setState(res.ok && count === 0 ? "ok" : "error");
        setExpanded({});
        onIssueCountChange(count);
      },
      (err: Error) => {
        if (seq !== seqRef.current || err.name === "AbortError") return;
        setErrorMsg(err.message);
        setState("error");
        onIssueCountChange(0);
      },
    );
  };

  // Reset when switching subject.
  useEffect(() => {
    abortRef.current?.abort();
    seqRef.current++;
    setState("idle");
    setReport(null);
    setErrorMsg(null);
    setExpanded({});
    onIssueCountChange(0);
  }, [kind, subjectId]);

  // Auto-run 1.5s after draft save (onDraftChange).
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | null = null;
    const unsubscribe = onDraftChange((changed) => {
      if (changed !== draftListenKey) return;
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => {
        runValidate(false);
      }, 1500);
    });
    return () => {
      if (timer) clearTimeout(timer);
      unsubscribe();
      abortRef.current?.abort();
    };
  }, [kind, subjectId, draftListenKey]);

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
        <button
          type="button"
          class="devrun-text-btn"
          disabled={!wfAvailable || state === "running"}
          onClick={() => runValidate(true)}
          title="执行 wfcheck --all-tables（全量主表检查）"
        >
          全表检查
        </button>
      </header>

      {!wfAvailable && status?.wfcheck.error ? (
        <div class="devrun-player-disabled">{status.wfcheck.error}</div>
      ) : null}

      {errorMsg ? <p class="small error-text" style={{ margin: 0 }}>{errorMsg}</p> : null}

      {state === "ok" && report ? (
        <p class="small muted" style={{ margin: 0 }}>
          已查 {report.summary.tables_checked} 表 · {report.summary.rows_checked} 行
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
                  onClick={() => {
                    const jumped = onLocateIssue ? onLocateIssue(issue) : false;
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
