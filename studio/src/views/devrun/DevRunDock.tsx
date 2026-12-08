// Shared right-hand DevRunDock (340px wide, or Drawer when viewport <1280px).
import type { ComponentChildren } from "preact";
import { useEffect, useState } from "preact/hooks";
import {
  DEFAULT_PRACTICE_QUEST, devrunApi, DevBattlePartySpec, DevRunKind, DevRunPresets,
  DevRunQuestOption, DevRunStatus, ValidationIssue,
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

export function DevRunDockFrame({ inDrawer, children }: { inDrawer?: boolean; children: ComponentChildren }) {
  return <aside class={"devrun-dock" + (inDrawer ? " in-drawer" : "")} aria-label="试战栏">{children}</aside>;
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
  inDrawer?: boolean;
  onLocateIssue?: (issue: ValidationIssue) => boolean;
}) {
  const [status, setStatus] = useState<DevRunStatus | null>(null);
  const [presets, setPresets] = useState<DevRunPresets | null>(null);
  const validation = useDevRunValidation(kind, subjectId, draftListenKey);
  const issueCount = validation.report?.issues.length ?? 0;
  const [selectedQuest, setSelectedQuest] = useState<DevRunQuestOption>(initialQuest ?? DEFAULT_PRACTICE_QUEST);
  const [partyMode, setPartyMode] = useState<PartyPresetMode>("default");
  const [party, setParty] = useState<DevBattlePartySpec | null>(null);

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
    <DevRunDockFrame inDrawer={inDrawer}>
      <ValidateCard
        validation={validation}
        status={status}
        onLocateIssue={onLocateIssue}
      />
      <SimulateCard
        kind={kind}
        subjectId={subjectId}
        draftRevision={draftRevision}
        status={status}
        issueCount={issueCount}
        presets={presets}
        selectedQuest={selectedQuest}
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
        status={status}
        issueCount={issueCount}
        selectedQuest={selectedQuest}
        party={party}
        partyLabel={partyLabel}
      />
      <ExportCard key={`${kind}:${subjectId}:${draftRevision}`} kind={kind} subjectId={subjectId}
        validate={() => validation.runValidate(false, true)}
        validating={validation.state === "running"}
        hasIssues={issueCount > 0} />
    </DevRunDockFrame>
  );
}
