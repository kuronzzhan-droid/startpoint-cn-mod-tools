import { useEffect, useMemo, useState } from "preact/hooks";
import { onDraftChange, type DraftChange } from "../../api";
import type { ComponentChildren } from "preact";
import { boss, bossKey, bossSubject, BossOptions, StageRead, StageRule } from "../../bossApi";
import { devrunApi, DevRunStatus, ValidationIssue } from "../../devrunApi";
import { href } from "../../router";
import { ChangesPanel } from "../Changes";
import { Drawer, ElementBadge, Notice } from "../common";
import { Loading } from "../Loading";
import { useIsNarrowDock } from "../devrun/DevRunDock";
import { ExportCard } from "../devrun/ExportCard";
import { useDevRunValidation, ValidateCard } from "../devrun/ValidateCard";
import { ChecksPanel } from "./BossChecks";
import { PreviewState } from "./BossParams";
import { StageOverview } from "./BossStageOverview";
import { questElement, useBossList } from "./bossModel";
import { StageEntryEditor, StageRewardEditor, StageShopEditor } from "./StageEntry";
import { StageEncounter } from "./StageEncounter";
import { StagePhases } from "./StagePhases";
import { StageTerrain } from "./StageTerrain";
import { stageLocation, StageTab } from "./stageAuthoring";

const tabs: { id: StageTab; label: string }[] = [
  { id: "overview", label: "总览" }, { id: "encounter", label: "遭遇" },
  { id: "terrain", label: "地形" }, { id: "rewards", label: "奖励" },
  { id: "shop", label: "商店与武器" }, { id: "behavior", label: "行为" },
  { id: "params", label: "入口" },
];

export function StageDetail({ quest, tab, sub, renderChange }: {
  quest: string; tab?: string; sub?: string;
  renderChange: (change: DraftChange, actions: { busy: boolean; onRevert: () => void }) => ComponentChildren;
}) {
  const [draft, setDraft] = useState<StageRead | null>(null);
  const [error, setError] = useState("");
  const [request, setRequest] = useState(0);
  const [preview, setPreview] = useState<PreviewState | null>(null);
  const [options, setOptions] = useState<BossOptions | null>(null);
  const { list } = useBossList();
  const [lastTab, setLastTab] = useState<StageTab>("overview");
  const drawer = tab === "changes";
  const active = drawer ? lastTab : tabs.find((item) => item.id === tab)?.id ?? "overview";
  const narrow = useIsNarrowDock();
  const [dockOpen, setDockOpen] = useState(false);
  const [located, setLocated] = useState<ReturnType<typeof stageLocation>>(null);
  const reload = () => setRequest((value) => value + 1);
  const link = (target?: string) => href({ work: "content", shop: "boss", quest, tab: target });
  const revision = draft?.changeset.revision;
  const subject = useMemo(() => bossSubject(quest, revision), [quest, revision]);
  const back = <a class="back" href={href({ work: "content", shop: "boss" })}>← 全部副本</a>;

  useEffect(() => onDraftChange((key) => { if (key === bossKey(quest)) reload(); }), [quest]);
  useEffect(() => {
    const controller = new AbortController();
    boss.stage(quest, controller.signal).then(
      (response) => { if (!controller.signal.aborted) { setDraft(response); setError(""); } },
      (failure: Error) => { if (!controller.signal.aborted) setError(failure.message); },
    );
    return () => controller.abort();
  }, [quest, request]);
  useEffect(() => {
    let live = true;
    boss.options().then((value) => { if (live) setOptions(value); }, () => {});
    return () => { live = false; };
  }, []);
  useEffect(() => { if (!drawer) setLastTab(active); }, [active, drawer]);
  useEffect(() => { setPreview(null); }, [revision]);
  useEffect(() => {
    if (!located || located.tab !== active || !draft) return;
    const section = document.querySelector<HTMLElement>(`[data-stage-anchor="${located.tab}"]`);
    const keys = Array.from(section?.querySelectorAll<HTMLElement>("[data-stage-key]") ?? []);
    const target = keys.find((row) => row.dataset.stageKey === located.key)
      ?? keys.find((row) => row.dataset.stageKey && located.key.startsWith(row.dataset.stageKey + "/")) ?? section;
    if (target) {
      const focus = target.querySelector<HTMLElement>("input, select, textarea, button") ?? target;
      focus.focus({ preventScroll: true });
      target.scrollIntoView({ block: "nearest" });
    }
  }, [active, located, draft]);

  function locate(rule: string, logical: string, path: (string | number)[]) {
    const result = stageLocation(rule, logical, path);
    if (!result) return false;
    setLocated(result);
    setDockOpen(false);
    location.hash = link(result.tab);
    return true;
  }
  const locateCheck = (check: StageRule) => locate(check.rule, check.logical ?? check.location ?? "", check.path ?? []);
  const locateIssue = (issue: ValidationIssue) => locate("", issue.table, [issue.row_key, issue.column]);

  if (error || (!draft && !drawer)) return <section class="page">{back}
    {error ? <Notice kind="error">{error}</Notice> : <Loading label="正在读取副本草稿……" />}
  </section>;
  if (!draft) return <Loading label="正在读取副本草稿……" />;
  const entry = draft.activity ?? draft.practice;
  const props = { quest, draft, onPreview: setPreview, onWritten: reload };
  const element = questElement(String(draft.encounter?.recommendedElement ?? ""));
  const checks = preview?.checks ?? draft.checks;
  const rail = (inDrawer: boolean) => <StageDock quest={quest} revision={draft.changeset.revision}
    inDrawer={inDrawer} onLocateIssue={locateIssue} />;

  return <section class="page detail boss-detail-page has-devrun-dock">
    {back}
    <header class="char-header boss-header">
      <ElementBadge element={element ?? "—"} />
      <div class="char-header-main">
        <h1>{draft.practice?.spec?.name || draft.activity?.name || "副本草稿"}</h1>
        <div class="muted"><span class="mono">{draft.questId}</span> · 修订 {revision}
          {entry && <> · <span class="mono">{entry.selector}</span></>}
        </div>
      </div>
      <div class="char-header-side"><div class="header-actions">
        {narrow && <button type="button" class="header-btn" onClick={() => setDockOpen(true)}>试战</button>}
        <a class="header-btn" href={link("changes")}>本次修改 <span class="count">{draft.changeset.changes.length}</span></a>
      </div></div>
    </header>
    <nav class="tabs" role="tablist" aria-label="副本内容">
      {tabs.map((item) => <a key={item.id} role="tab" aria-selected={active === item.id}
        class={active === item.id ? "active" : ""} href={link(item.id)}>{item.label}</a>)}
    </nav>
    <div class={"boss-layout" + (narrow ? "" : " with-devrun-dock")}>
      <aside class="boss-side"><h4>副本身份</h4>
        <dl class="kv"><dt>quest</dt><dd class="mono">{draft.allocation.quest}</dd>
          <dt>奖励组</dt><dd class="mono">{draft.allocation.reward}</dd></dl>
      </aside>
      <div class="boss-main">
        <div key={`${active}:${revision}`}>
          {active === "overview" && <StageOverview draft={draft} onJump={(target, key) => {
            setLocated({ tab: target, key }); location.hash = link(target);
          }} />}
          {active === "encounter" && <StageEncounter {...props} list={list} options={options} />}
          {active === "terrain" && <StageTerrain {...props} locateWave={located?.tab === "terrain" ? located.key : undefined} />}
          {active === "behavior" && <StagePhases {...props} />}
          {active === "params" && <StageEntryEditor {...props} />}
          {active === "rewards" && <StageRewardEditor {...props} />}
          {active === "shop" && <StageShopEditor {...props} />}
        </div>
        {narrow && <ChecksPanel title="草稿检查" checks={checks} onLocate={locateCheck} />}
      </div>
      {!narrow && <div class="boss-right-rail">
        {rail(false)}
        <ChecksPanel title="草稿检查" checks={checks} state={preview?.state === "running" ? "running" : undefined} onLocate={locateCheck} />
      </div>}
    </div>
    {narrow && dockOpen && <Drawer title="试战" onClose={() => setDockOpen(false)}>{rail(true)}</Drawer>}
    {drawer && <Drawer title="本次修改" onClose={() => { location.hash = link(active); }}>
      <ChangesPanel characterId={quest} subject={subject} openDelivery={sub ?? null}
        renderChange={renderChange} />
    </Drawer>}
  </section>;
}

function StageDock({ quest, revision, inDrawer, onLocateIssue }: {
  quest: string; revision: number; inDrawer: boolean; onLocateIssue: (issue: ValidationIssue) => boolean;
}) {
  const [status, setStatus] = useState<DevRunStatus | null>(null);
  const validation = useDevRunValidation("boss", quest, bossKey(quest));
  useEffect(() => { devrunApi.status().then(setStatus, () => {}); }, []);
  return <aside class={"devrun-dock" + (inDrawer ? " in-drawer" : "")} aria-label="试战栏">
    <ValidateCard validation={validation} status={status} onLocateIssue={onLocateIssue} />
    <ExportCard key={revision} kind="boss" subjectId={quest} validating={validation.state === "running"}
      hasIssues={Boolean(validation.report?.issues.length)} validate={() => validation.runValidate(false, true)} />
  </aside>;
}
