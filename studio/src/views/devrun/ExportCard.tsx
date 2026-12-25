import { useEffect, useRef, useState } from "preact/hooks";
import { devrunApi, DevRunExport, DevRunKind, ExportDestination, ExportFlag, ValidationReport } from "../../devrunApi";

const DESTINATION: Record<ExportDestination, string> = {
  overlay: "客户端覆盖层",
  full: "需整包",
  server: "服务端",
};
const FLAGS: Record<ExportFlag, { label: string; hint: string }> = {
  certificate: { label: "证书表", hint: "需更新联机证书清单" },
  battle: { label: "战斗表", hint: "PC 与安卓需同版同发" },
};

type ExportCardProps = {
  validate: () => Promise<ValidationReport | undefined>;
  validating: boolean;
  hasIssues: boolean;
} & (
  | { kind: DevRunKind; subjectId: string; exportValidated?: never }
  | { kind?: never; subjectId?: never;
      exportValidated: (report: ValidationReport | undefined, signal: AbortSignal) => Promise<DevRunExport> }
);

export function ExportCard({ kind, subjectId, validate, validating, hasIssues, exportValidated }: ExportCardProps) {
  const [result, setResult] = useState<DevRunExport | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const controllerRef = useRef<AbortController | null>(null);
  useEffect(() => () => controllerRef.current?.abort(), []);

  async function generate() {
    const controller = new AbortController();
    controllerRef.current = controller;
    setBusy(true);
    setResult(null);
    setError("");
    try {
      const report = await validate();
      if (controller.signal.aborted) return;
      let exported: DevRunExport;
      if (exportValidated) {
        exported = await exportValidated(report, controller.signal);
      } else {
        if (!report?.draftHash) throw new Error("请取得当前候选的校验报告后再导出");
        exported = await devrunApi.exportDraft({
          kind, id: subjectId, revision: report.revision, draftHash: report.draftHash,
        }, controller.signal);
      }
      if (!controller.signal.aborted) setResult(exported);
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  async function openDirectory() {
    if (!result) return;
    setError("");
    try {
      await devrunApi.openExport(result.exportId, controllerRef.current?.signal);
    } catch (err) {
      if (!controllerRef.current?.signal.aborted) setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <section class="devrun-card" aria-label="导出">
      <header class="devrun-card-head"><h3>导出</h3></header>
      <div class="devrun-export-actions">
        <button type="button" disabled={busy || validating} onClick={generate}>
          {busy ? validating ? "检查中…" : "生成中…" : "生成发布包"}
        </button>
        {hasIssues ? <span class="devrun-warn-inline">有校验问题</span> : null}
      </div>
      {result ? <>
        {result.status === "blocked" && <div class="devrun-player-disabled" role="status">
          诊断导出 · 发布输入资格已阻断
          <ul>{result.blockers?.map((issue, i) => <li key={i}>
            {issue.code} · <code>{issue.pointer}</code>{issue.message && ` · ${issue.message}`}
          </li>)}</ul>
        </div>}
        <table class="devrun-export-table" aria-label="导出文件">
          <thead><tr><th scope="col">逻辑路径</th><th scope="col">去向</th></tr></thead>
          <tbody>
            {result.files.map((file) => (
              <tr key={`${file.destination}:${file.logicalPath}`}>
                <td class="mono">{file.logicalPath}</td>
                <td>
                  <span class="devrun-chip">{DESTINATION[file.destination]}</span>
                  {file.flags.map((flag) => (
                    <div class="devrun-export-flag" key={flag}>
                      <span class={`devrun-chip ${flag === "certificate" ? "error" : "warn"}`}>{FLAGS[flag].label}</span>
                      <span class="small">{FLAGS[flag].hint}</span>
                    </div>
                  ))}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <div class="devrun-export-actions">
          <span class="small muted">{result.files.length} 个文件 · {Object.entries(result.counts)
            .filter(([, count]) => count > 0).map(([key, count]) => `${DESTINATION[key as ExportDestination]} ${count}`).join(" · ")}</span>
          <button type="button" onClick={openDirectory}>打开输出目录</button>
        </div>
        {result.draftHash ? <div class="small mono muted" title={result.draftHash}>
          候选 {result.draftHash.slice(0, 12)}{result.revision != null ? ` · 修订 ${result.revision}` : ""}
        </div> : null}
        <div class="small mono muted devrun-export-path">{result.output}</div>
      </> : null}
      {error ? <p class="small error-text" role="alert">{error}</p> : null}
    </section>
  );
}
