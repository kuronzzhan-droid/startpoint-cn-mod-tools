// Shared right-hand DevRunDock (340px wide, or Drawer when viewport <1280px).
import { useEffect, useState } from "preact/hooks";
import {
  BaselineQuest, boundStageQuest, DEFAULT_PRACTICE_QUEST, devrunApi, draftRequestRevision, DevBattlePartySpec,
  DevRunKind, DevRunPresets, DevRunQuestOption, DevRunStatus, SHARED_BATTLE_NOTICE, ValidationIssue,
} from "../../devrunApi";
import { BattleCard } from "./BattleCard";
import { ExportCard } from "./ExportCard";
import { PartyPresetMode, SimulateCard } from "./SimulateCard";
import { useDevRunValidation, ValidateCard } from "./ValidateCard";
import "./devrun.css";

/** True when viewport width <1280px: DevRunDock collapses to header button「试战」+ Drawer. */
export function useIsNarrowDock(): boolean {
  const [narrow, setNarrow] = useState(() =>
    typeof window !== "undefined" ? window.innerWidth < 1280 : false,
  );
  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    const mq = window.matchMedia("(max-width: 1279px)");
    const update = () => setNarrow(mq.matches);
    update();
    mq.addEventListener("change", update);
    return () => mq.removeEventListener("change", update);
  }, []);
  return narrow;
}

export function DevRunDock({
  kind,
  subjectId,
  draftListenKey,
  draftRevision,
  characterId,
  element,
  initialQuest,
  siblingQuests,
  baselineQuest,
  bindStageEntry = false,
  inDrawer,
  onLocateIssue,
}: {
  kind: DevRunKind;
  subjectId: string;
  draftListenKey: string;
  draftRevision: string;
  characterId?: string;
  element?: string | null;
  initialQuest?: DevRunQuestOption;
  siblingQuests?: DevRunQuestOption[];
  baselineQuest?: BaselineQuest;
  bindStageEntry?: boolean;
  inDrawer?: boolean;
  onLocateIssue?: (issue: ValidationIssue) => boolean;
}) {
  const [status, setStatus] = useState<DevRunStatus | null>(null);
  const [presets, setPresets] = useState<DevRunPresets | null>(null);
  const validation = useDevRunValidation(kind, subjectId, draftListenKey, draftRevision);
  const revision = draftRequestRevision(draftRevision);
  const candidate = { revision, draftHash: validation.report?.draftHash };
  const issueCount = validation.report?.issues.length ?? 0;
  const [selectedQuest, setSelectedQuest] = useState<DevRunQuestOption>(initialQuest ?? DEFAULT_PRACTICE_QUEST);
  const [partyMode, setPartyMode] = useState<PartyPresetMode>("default");
  const [party, setParty] = useState<DevBattlePartySpec | null>(null);
  const trialQuest = bindStageEntry ? boundStageQuest(validation.report, revision, initialQuest) : selectedQuest;
  const trialNotice = initialQuest?.quest_category === 26 || validation.report?.entry?.category === 26
    ? SHARED_BATTLE_NOTICE : initialQuest ? "请先校验当前候选" : "请先挂载练习或 Advent 单人入口";

  useEffect(() => {
    devrunApi.status().then(setStatus, () => setStatus(null));
  }, []);

  useEffect(() => {
    if (initialQuest) setSelectedQuest(initialQuest);
    else if (kind === "character") setSelectedQuest(DEFAULT_PRACTICE_QUEST);
  }, [kind, subjectId, initialQuest?.quest_category, initialQuest?.quest_id]);

  useEffect(() => {
    let active = true;
    setPartyMode("default");
    devrunApi.presets({ characterId, element: element ?? undefined }).then(
      (res) => {
        if (!active) return;
        setPresets(res);
        setParty(res.defaultParty);
      },
      () => { if (active) setPresets(null); },
    );
    return () => { active = false; };
  }, [kind, subjectId, characterId, element]);

  const partyLabel = partyMode === "default"
    ? (kind === "character" ? "当前角色 + 同属性常用队" : "推荐属性常用队")
    : partyMode === "solo" ? "当前角色单人" : "自定义队伍";

  return (
    <aside class={"devrun-dock" + (inDrawer ? " in-drawer" : "")} aria-label="试战栏">
      <ValidateCard
        validation={validation}
        status={status}
        onLocateIssue={onLocateIssue}
      />
      {trialQuest ? <>
        <SimulateCard
          kind={kind}
          subjectId={subjectId}
          draftRevision={draftRevision}
          candidate={candidate}
          baselineQuest={baselineQuest}
          status={status}
          issueCount={issueCount}
          presets={presets}
          selectedQuest={trialQuest}
          onQuestChange={setSelectedQuest}
          siblingQuests={siblingQuests}
          partyMode={partyMode}
          onPartyModeChange={setPartyMode}
          party={party}
          onPartyChange={setParty}
          currentCharacterId={characterId}
        />
        <BattleCard
          kind={kind}
          subjectId={subjectId}
          candidate={candidate}
          status={status}
          issueCount={issueCount}
          selectedQuest={trialQuest}
          party={party}
          partyLabel={partyLabel}
        />
      </> : <p class="small muted">{trialNotice}</p>}
      <ExportCard key={`${kind}:${subjectId}:${draftRevision}`} kind={kind} subjectId={subjectId}
        validate={() => validation.runValidate(false, true)}
        validating={validation.state === "running"}
        hasIssues={issueCount > 0} />
    </aside>
  );
}
