import { useDevRunValidation } from "./devrun/ValidateCard";
import { lazyView } from "../lazyView";
import { Loading } from "./Loading";
import { TranslationBadge } from "./TranslationBadge";
import { useEffect, useRef, useState } from "preact/hooks";
import { ability as textApi, AbilityGroup, AbilityRow, api, CharacterDetail, ColumnLabel, onDraftChange } from "../api";
import { parseIssueRowKey, ValidationIssue } from "../devrunApi";
import { href, Route } from "../router";
import { Avatar, Drawer, Notice, OriginBadge, Rarity, StatusStrip } from "./common";
import { ChangesPanel, characterSubject, useDraft } from "./Changes";
import type { PixelSub } from "./PixelGroup";
import { InfoTip, useDeliveries } from "./Delivery";
import { deviceCell, sameDraft } from "./DeviceResult";
import { AbilityProvider, KeyEditor, PendingBar, useAbilityWorkspace, useWorkspace } from "./AbilityEditor";
import { pendingCount } from "./abilityModel";
import { AttachControl, SkillTiers, slotOf } from "./KeyTools";
import { CharacterProfileBadge, ProgramCapChip } from "./ClientProfile";
import { DevRunDock, useIsNarrowDock } from "./devrun/DevRunDock";
import type { AuthoringChangeset } from "../characterAuthoringApi";
import { authoringIssue } from "./characterAuthoring/issues";

const CharacterCreate = lazyView(() => import("./CharacterCreate"), "CharacterCreate");

const AssetsTab = lazyView(() => import("./AssetsTab"), "AssetsTab");
const PixelGroup = lazyView(() => import("./PixelGroup"), "PixelGroup");
const PortraitEditor = lazyView(() => import("./PortraitEditor"), "PortraitEditor");
const VoiceTab = lazyView(() => import("./VoiceTab"), "VoiceTab");
const TextTab = lazyView(() => import("./TextTab"), "TextTab");
const SkillPreview = lazyView(() => import("./TimelinePreview"), "SkillPreview");
const Handoff = lazyView(() => import("./Handoff"), "Handoff");
const SkillTemplate = lazyView(() => import("./SkillTemplate"), "SkillTemplate");
const PfActionWorkshop = lazyView(() => import("./PfActionWorkshop"), "PfActionWorkshop");
const SummonWorkshop = lazyView(() => import("./SummonWorkshop"), "SummonWorkshop");
const WikiCard = lazyView(() => import("./WikiCard"), "WikiCard");
const VariantBatch = lazyView(() => import("./VariantBatch"), "VariantBatch");

// Seven groups (C1): 能力（一板/二板/三板）｜技能｜文案｜立绘｜像素（预览/单动作替换/工坊/整族导入）｜语音｜交接单;
// 本次修改 and 资源 open as header drawers.
const GROUPS: { id: string; label: string; ability?: boolean }[] = [
  { id: "ability", label: "能力", ability: true },
  { id: "skill", label: "技能", ability: true },
  { id: "text", label: "文案", ability: true },
  { id: "portrait", label: "立绘" },
  { id: "pixel", label: "像素" },
  { id: "voice", label: "语音" },
  { id: "wiki", label: "Wiki 卡片" },
  { id: "handoff", label: "交接单" },
  { id: "variants", label: "复制为变体" },
];
const BOARDS = [{ id: "board1", label: "一板" }, { id: "board2", label: "二板" }, { id: "board3", label: "三板（觉醒）" }];
// Old deep links keep working.
const LEGACY: Record<string, [string, string?]> = {
  board1: ["ability", "board1"], board2: ["ability", "board2"], board3: ["ability", "board3"],
  "pixel-import": ["pixel", "replace"], workshop: ["pixel", "breakdown"],
};

export function CharacterDetailView({ id, tab, sub }: { id: string; tab?: string; sub?: string }) {
  const [detail, setDetail] = useState<CharacterDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const drawer = tab === "changes" || tab === "assets" ? tab : null;
  const draft = useDraft(id);
  const document = draft.view?.changeset as AuthoringChangeset | null | undefined;
  const formal = document?.characterAuthoring;
  const [lastGroup, setLastGroup] = useState<[string, string?]>(["ability"]);
  const groups = formal ? [
    { id: "authoring", label: "角色草稿" },
    ...GROUPS.filter((g) => detail || g.id === "voice"),
  ] : GROUPS;
  const [wantedGroup, wantedSub] = drawer ? lastGroup
    : tab === "authoring" && formal ? [tab, sub]
    : GROUPS.some((g) => g.id === tab) ? [tab!, sub] : LEGACY[tab ?? ""] ?? [formal ? "authoring" : "ability"];
  const media = formal && (wantedGroup === "portrait" || wantedGroup === "pixel");
  const group = formal && !detail && wantedGroup !== "voice" && !media ? "authoring" : wantedGroup;
  const groupSub = media ? "media" : wantedSub;
  useEffect(() => { if (!drawer) setLastGroup([group, groupSub]); }, [group, groupSub, drawer]);
  const workspace = useAbilityWorkspace(id, GROUPS.find((g) => g.id === group)?.ability ?? false);
  const built = useDeliveries(id);
  const narrowDock = useIsNarrowDock();
  const [devrunOpen, setDevrunOpen] = useState(false);
  const [highlight, setHighlight] = useState<{
    table?: string; key?: string; rowIndex?: number | null; level?: string | null; column?: string;
    field?: string; seq: number;
  } | null>(null);
  const mainCol = useRef<HTMLDivElement>(null);
  const link = (g: string, s?: string): Route => ({ work: "content", shop: "characters", id, tab: g, sub: s });

  useEffect(() => {
    if (!highlight) return;
    let cancelled = false;
    let attempts = 0;
    let timer: ReturnType<typeof setTimeout>;
    let marked: Element | null = null;
    const applyHighlight = () => {
      if (cancelled) return;
      const root = mainCol.current;
      if (!root) return;
      const esc = (v: string) => (typeof CSS !== "undefined" && CSS.escape ? CSS.escape(v) : v.replace(/"/g, '\\"'));
      let target: Element | null = null;
      if (highlight.field) {
        const find = (field: string) => root.querySelector(`[data-authoring-field="${esc(field)}"]`);
        target = find(highlight.field);
        if (!target && attempts >= 24) {
          const segments = highlight.field.split(".");
          while (segments.length > 1 && !target) {
            segments.pop();
            target = find(segments.join("."));
          }
        }
      } else if (highlight.table && highlight.key) {
        const base = `[data-devrun-table="${esc(highlight.table)}"][data-devrun-key="${esc(highlight.key)}"]`;
        const row = highlight.level ? `[data-devrun-level="${esc(highlight.level)}"]`
          : highlight.rowIndex != null ? `[data-devrun-row="${highlight.rowIndex}"]` : "";
        target = root.querySelector(base + row) ?? root.querySelector(base);
        if (highlight.column) target = target?.querySelector(`[data-devrun-column="${esc(highlight.column)}"]`) ?? target;
      }
      if (target) {
        marked = target;
        target.classList.add("devrun-highlight");
        const closed = target.closest<HTMLDetailsElement>("details:not([open])");
        if (closed) closed.open = true;
        const control = target.querySelector<HTMLElement>("input:not([disabled]), textarea, select") ??
          (target instanceof HTMLElement && target.matches("input:not([disabled]), textarea, select") ? target : null);
        control?.focus({ preventScroll: true });
        target.scrollIntoView({ block: "center" });
        return;
      }
      if (attempts++ < 24) timer = setTimeout(applyHighlight, 80);
    };
    timer = setTimeout(applyHighlight, 40);
    return () => { cancelled = true; clearTimeout(timer); marked?.classList.remove("devrun-highlight"); };
  }, [highlight, group, groupSub, workspace.state]);

  useEffect(() => {
    let active = true;
    let requested = 0;
    let controller: AbortController | undefined;
    setDetail(null);
    setError(null);
    const reload = () => {
      const request = ++requested;
      controller?.abort();
      controller = new AbortController();
      api.character(id, controller.signal).then((value) => {
        if (active && request === requested) { setDetail(value); setError(null); }
      }, (e: Error) => { if (active && request === requested) setError(e.message); });
    };
    reload();
    const unsubscribe = onDraftChange((changed) => { if (changed === id) reload(); });
    return () => { active = false; controller?.abort(); unsubscribe(); };
  }, [id]);

  const draftRevision = draft.view?.changeset ? `${draft.view.changeset.revision}-${draft.view.changeset.updatedAt}` : "base";
  const validation = useDevRunValidation("character", id, id, draftRevision, {
    revision: draft.view?.changeset?.revision,
  });
  if (error && !formal && (draft.view || draft.error)) return <section class="page"><BackLink /><Notice kind="error">读取角色失败：{error}</Notice></section>;
  if (!detail && !formal) return <section class="page"><BackLink /><Loading label={`正在读取角色 ${id}……`} /></section>;

  const input = formal?.progress ?? formal?.input;
  const name = detail?.name ?? input?.text?.name ?? document?.code ?? id;
  const element = detail?.element ?? ["火", "水", "雷", "风", "光", "暗"][input?.base?.identity.element ?? -1] ?? "";
  const rarity = detail?.rarity ?? input?.base?.identity.rarity;
  const awakeCount = detail?.boards.find((b) => b.id === "board3")?.slots.length ?? 0;
  const status = draft.view?.status;
  const unwritten = pendingCount(workspace.pending);
  const isAbilityGroup = GROUPS.find((g) => g.id === group)?.ability ?? false;
  const closeDrawer = () => { location.hash = href(link(group, groupSub)); };


  const locateIssue = (issue: ValidationIssue) => {
    const tbl = (issue.table || "").replace(/^.*\//, "").replace(/\.orderedmap$/, "");
    const parsed = parseIssueRowKey(issue.row_key || "");
    const seq = Date.now();
    const target = formal ? authoringIssue(issue, id) : null;
    if (target) {
      location.hash = href(link("authoring", target.step));
      setHighlight({ field: target.field, seq });
      if (narrowDock) setDevrunOpen(false);
      return true;
    }
    if (!detail) return false;
    if (tbl === "leader_ability") {
      location.hash = href(link("ability", "board1"));
      setHighlight({ table: "leader_ability", key: parsed.key || detail.leader.key, rowIndex: parsed.rowIndex, level: null, seq });
      if (narrowDock) setDevrunOpen(false);
      return true;
    }
    if (tbl === "ability") {
      let targetBoard = "board1";
      for (const board of detail.boards) {
        const hit = board.slots.find((s) => s.key === parsed.key);
        if (hit) {
          targetBoard = board.id;
          if (board.id !== "board3") break;
        }
      }
      location.hash = href(link("ability", targetBoard));
      setHighlight({ table: "ability", key: parsed.key, rowIndex: parsed.rowIndex, level: null, seq });
      if (narrowDock) setDevrunOpen(false);
      return true;
    }
    if (tbl === "action_skill") {
      if (formal && parsed.key && parsed.key !== document?.code &&
          !workspace.state?.entries.some((entry) => entry.table === "action_skill" && entry.key === parsed.key)) return false;
      location.hash = href(link("skill", "data"));
      setHighlight({ table: "action_skill", key: parsed.key, rowIndex: parsed.rowIndex, level: parsed.level, column: issue.column.replace(/^c?(\d+)$/, "$1"), seq });
      if (narrowDock) setDevrunOpen(false);
      return true;
    }
    if (tbl === "custom_ability_string" && parsed.key) {
      const sourceHash = location.hash;
      return textApi.text(detail.id).then((panel) => {
        if (location.hash !== sourceHash) return false;
        if (!panel.fields.some((field) => field.surface === tbl && field.key === parsed.key)) return false;
        location.hash = href(link("text", parsed.key));
        if (narrowDock) setDevrunOpen(false);
        return true;
      }, () => false);
    }
    if (tbl === "character_text") {
      if (tbl === "character_text" && parsed.key && parsed.key !== id) return false;
      location.hash = href(link("text"));
      const column = issue.column.replace(/^c?(\d+)$/, "$1");
      setHighlight({ field: "character_text." + column, seq });
      if (narrowDock) setDevrunOpen(false);
      return true;
    }
    return false;
  };

  return (
    <AbilityProvider value={workspace}>
    <section class="page detail has-devrun-dock">
      <BackLink />
      <header class="char-header">
        <Avatar id={id} element={element} size={64} />
        <div class="char-header-main">
          <h1>
            {name}
            {rarity ? <Rarity value={rarity} /> : null}
          </h1>
          <div class="muted">
            {detail ? [detail.title || "（无称号）", detail.type, detail.role, detail.races.join("、")].filter(Boolean).join(" · ")
              : input?.text?.title}
          </div>
        </div>
        <div class="char-header-side">
          <div class="header-actions">
            {narrowDock ? (
              <button type="button" class="header-btn" onClick={() => setDevrunOpen(true)} title="打开校验、数值预演与游戏内试战">
                试战
              </button>
            ) : null}
            <a class={"header-btn" + (status?.state === "dirty" ? " dirty" : status?.changes ? " saved" : "")}
              href={href(link("changes"))} title={status?.label ?? "无草稿改动"}>
              本次修改 <span class="count">{status?.changes ?? 0}</span>{status?.state === "dirty" ? <span class="dot" title="未保存" /> : null}
            </a>
            {detail ? <a class="header-btn" href={href(link("assets"))} title="角色的全部资源文件">资源</a> : null}
          </div>
          <span class="char-meta">{detail ? <><CharacterProfileBadge cid={id} /> <OriginBadge origin={detail.origin} /></> : null} <span class="char-id" title={"代码名 " + (detail?.code ?? document?.code)}>ID {id}</span></span>
        </div>
      </header>
      <StatusStrip draft={draft.view?.status ?? null} checks={draft.view?.changeset?.changes.flatMap((c) => c.checks) ?? []}
        build={(built.list ?? []).find((d) => sameDraft(d, draft.view?.changeset) && draft.view?.status.state === "saved") ?? null}
        device={deviceCell(built.list, draft.view?.changeset?.revision)}
        deviceLink={(name) => href(link("changes", name))} />
      <div class={narrowDock ? "" : "detail-with-dock"}>
        <div class="detail-main-col" ref={mainCol}>
          <nav class="tabs" role="tablist" aria-label="角色内容">
            {groups.map((g) => (
              <a role="tab" aria-selected={group === g.id} class={group === g.id ? "active" : ""} href={href(link(g.id))} onClick={() => setHighlight(null)}>
                {g.label}
                {g.ability && unwritten && !isAbilityGroup && g.id === "ability" ? <span class="count dirty" title="词条有未写入的修改">{unwritten}</span> : null}
              </a>
            ))}
          </nav>
          {!isAbilityGroup && unwritten ? (
            <p class="small warn-text">词条/文案有 {unwritten} 项未写入：回到 <a href={href(link("ability"))}>能力</a>、技能或文案页写入或放弃。</p>
          ) : null}
          {group === "authoring" || media ? <>
            {error && input?.base && input.skill && input.text ? <Notice kind="error">{error}</Notice> : null}
            <CharacterCreate id={id} initialStep={groupSub} embedded focusField={highlight?.field} />
          </> : group === "voice" ? <VoiceTab characterId={id} />
          : !detail ? null : group === "ability" ? (
            <AbilityGroupPage detail={detail} sub={groupSub} awakeCount={awakeCount} link={(s) => link("ability", s)} />
          ) : group === "skill" ? (
            <SkillGroupPage detail={detail} sub={groupSub} link={(s) => link("skill", s)}
              onText={() => { location.hash = href(link("text")); }} />
          ) : group === "text" ? (
            <TextTab characterId={detail.id} focusKey={groupSub} />
          ) : group === "portrait" ? (
            <PortraitEditor characterId={detail.id} />
          ) : group === "pixel" ? (
            <PixelGroup characterId={detail.id} sub={groupSub} link={(s: PixelSub) => link("pixel", s)} />
          ) : group === "wiki" ? (
            <WikiCard cid={detail.id} />
          ) : group === "variants" ? (
            <VariantBatch key={detail.id} characterId={detail.id} />
          ) : group === "handoff" ? (
            <Handoff characterId={detail.id} />
          ) : null}
          {isAbilityGroup ? <PendingBar /> : null}
        </div>
        {!narrowDock ? (
          <DevRunDock
            kind="character"
            subjectId={id}
            validation={validation}
            draftRevision={draftRevision}
            characterId={id}
            element={element}
            formalCharacter={!!formal}
            onLocateIssue={locateIssue}
          />
        ) : null}
      </div>
      {narrowDock && devrunOpen ? (
        <Drawer title="试战" onClose={() => setDevrunOpen(false)}>
          <DevRunDock
            kind="character"
            subjectId={id}
            validation={validation}
            draftRevision={draftRevision}
            characterId={id}
            element={element}
            formalCharacter={!!formal}
            inDrawer
            onLocateIssue={locateIssue}
          />
        </Drawer>
      ) : null}
      {drawer === "changes" ? (
        <Drawer title={<>本次修改 <span class="small muted">{status?.label}</span></>} onClose={closeDrawer}>
          <ChangesPanel characterId={id} subject={formal ? characterSubject(id, document?.revision) : undefined} openDelivery={sub ?? null} />
        </Drawer>
      ) : drawer === "assets" ? (
        <Drawer title="全部资源" wide onClose={closeDrawer}>
          <AssetsTab characterId={id} />
        </Drawer>
      ) : null}
    </section>
    </AbilityProvider>
  );
}

function BackLink() {
  return <a class="back" href={href({ work: "content", shop: "characters" })}>← 查找其他角色</a>;
}

function AbilityGroupPage({ detail, sub, awakeCount, link }: {
  detail: CharacterDetail; sub?: string; awakeCount: number; link: (sub: string) => Route;
}) {
  const active = BOARDS.some((b) => b.id === sub) ? sub! : "board1";
  return (
    <div class="group-page">
      <nav class="subnav" aria-label="能力">
        {BOARDS.map((b) => {
          const empty = b.id === "board3" && awakeCount === 0;
          return (
            <a class={(active === b.id ? "on" : "") + (empty ? " empty" : "")} href={href(link(b.id))}
              title={empty ? "这个角色没有觉醒替换/追加的能力行" : undefined} aria-disabled={empty || undefined}>
              {b.label}{b.id === "board3" ? <span class="count">{awakeCount}</span> : null}
            </a>
          );
        })}
      </nav>
      <BoardTab detail={detail} boardId={active} />
    </div>
  );
}

function BoardTab({ detail, boardId }: { detail: CharacterDetail; boardId: string }) {
  const board = detail.boards.find((b) => b.id === boardId)!;
  return (
    <div class="board">
      <p class="hint">
        {detail.boardRule}
        <InfoTip text={detail.describeNote} />
      </p>
      {boardId === "board1" ? (
        <AbilityCard title="队长技" table="leader_ability" group={detail.leader} rows={detail.leader.rows}
          columns={detail.columns.leader_ability} filter="all" />
      ) : null}
      {board.slots.length === 0 ? (
        <Notice>
          {boardId === "board3"
            ? "这个角色没有觉醒替换/追加的能力数据行，三板（觉醒）不开放。"
            : "这一板没有能力数据。"}
        </Notice>
      ) : (
        board.slots.map((group) => (
          <AbilityCard
            title={group.name}
            table="ability"
            group={group}
            rows={group.rows}
            columns={detail.columns.ability}
            awake={boardId === "board3"}
            filter={boardId === "board3" ? "awake" : "base"}
          />
        ))
      )}
    </div>
  );
}

function AbilityCard({ title, table, group, rows, columns, awake, filter }: {
  title: string; table: "ability" | "leader_ability"; group: AbilityGroup; rows: AbilityRow[]; columns: ColumnLabel[];
  awake?: boolean; filter: "base" | "awake" | "all";
}) {
  const hasOverride = group.descriptionSource === "游戏面板覆盖文案";
  const empty = !group.key || group.key === "(None)";
  const ws = useWorkspace();
  const slot = slotOf(table, group.key, ws?.state?.slots, group.slot);
  return (
    <article class="ability">
      <header>
        <h3>{title}</h3>
        <span class="muted key" title="词条键">{empty ? "未配置" : "键 " + group.key}</span>
        <span class="tag">{awake ? "觉醒行" : hasOverride ? "面板用覆盖文案" : "面板自动描述"}</span>
        <span class="spacer" />
        {awake ? null : <AttachControl table={table} slot={slot} title={title} />}
      </header>
      {hasOverride && !awake ? (
        <div class="override">
          <span class="label">玩家看到的文字（覆盖文案，在「文案」页编辑）</span>
          <TranslationBadge value={group.translation} /><p>{group.description}</p>
        </div>
      ) : null}
      {empty ? <p class="muted">{group.description}</p> : (
        <KeyEditor table={table} keyName={group.key} title={title} columns={columns}
          baseRows={rows.map((r) => r.values)} filter={filter} />
      )}
      {group.relatedPrograms.length ? (
        <details class="programs">
          <summary>关联程序 {group.relatedPrograms.length} 个</summary>
          <ul>
            {group.relatedPrograms.map((p) => (
              <li>
                <strong>{p.kind}</strong> <code>{p.program}</code> · 节点 {p.commandCount} <ProgramCapChip path={p.program} />
                {p.warning ? <span class="error-text"> {p.warning}</span> : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </article>
  );
}

const SKILL_SUBS = [
  { id: "data", label: "技能数据", hint: "能量、程序、档位等字段" },
  { id: "preview", label: "动作预览", hint: "技能 / 强化弹射 / 629 能力技的编排时间轴（L2）" },
  { id: "template", label: "技能模板", hint: "克隆官方技能，改倍率、属性、特效颜色，可在开头召唤协力角色" },
  { id: "pf", label: "强化弹射动作", hint: "克隆官方强化弹射三档，改属性和倍率，存成新动作键" },
  { id: "summon", label: "召唤角色", hint: "从 ★4 母本克隆召唤出来的协力角色：面板、技能、强化弹射类型" },
];

function SkillGroupPage({ detail, sub, link, onText }: {
  detail: CharacterDetail; sub?: string; link: (sub: string) => Route; onText: () => void;
}) {
  const active = SKILL_SUBS.some((s) => s.id === sub) ? sub! : "data";
  return (
    <div class="group-page">
      <nav class="subnav" aria-label="技能">
        {SKILL_SUBS.map((s) => (
          <a class={active === s.id ? "on" : ""} href={href(link(s.id))} title={s.hint} aria-current={active === s.id ? "page" : undefined}>{s.label}</a>
        ))}
      </nav>
      {active === "preview" ? <SkillPreview characterId={detail.id} />
        : active === "template" ? <SkillTemplate characterId={detail.id} />
        : active === "pf" ? <PfActionWorkshop characterId={detail.id} />
        : active === "summon" ? <SummonWorkshop characterId={detail.id} />
        : <SkillTab detail={detail} onText={onText} />}
    </div>
  );
}

function SkillTab({ detail, onText }: { detail: CharacterDetail; onText: () => void }) {
  const ws = useWorkspace();
  if (!detail.skills.length) return <Notice>没有找到技能数据。</Notice>;
  const skillKey = ws?.state?.entries.find((e) => e.table === "action_skill")?.key;
  return (
    <div class="board">
      <p class="hint">技能名和描述在「文案」页改（会同时改服务器上的文本）；这里改技能能量、程序等数值字段，以及档位的插入、删除和顺序。
        <InfoTip text="技术细节：action_skill 表；c0/c1 走 wf text 并同步两份服务端镜像；技能程序摘要来自技能 DSL（只列节点名称）。" />
        {" "}<button class="link" onClick={onText}>去文案页 →</button></p>
      <SkillTiers onText={onText} />
      {detail.switch ? (
        <Notice>技能切换：{detail.switch.label}（键 {detail.switch.key}）</Notice>
      ) : null}
      {detail.skills.map((s) => (
        <article class="ability">
          <header>
            <h3>{s.name || "（无名称）"}</h3>
            <span class="tag">{s.label}</span>
            <span class="muted key">{s.gaugeLabel}：{s.gauge ?? "—"}</span>
            <ProgramCapChip path={s.program} />
            <span class="spacer" />
            {s.kind === "main" && s.level === "1" ? <AttachControl table="action_skill" slot={0} title="技能" /> : null}
          </header>
          <TranslationBadge value={s.translation} /><p class="skill-text">{s.description || <em class="muted">（无文案）</em>}</p>
          <details class="programs">
            <summary>技能程序 · 节点 {s.commandCount}</summary>
            <p class="mono small">{s.program}</p>
            {s.warning ? <p class="error-text">{s.warning}</p> : null}
            <ul class="commands">{s.commands.map((c) => <li class="mono small">{c}</li>)}</ul>
          </details>
          {s.kind === "main" && skillKey ? (
            <KeyEditor table="action_skill" keyName={skillKey} level={s.level} title={s.label} columns={[]}
              baseRows={[s.raw]} filter="all" />
          ) : (
            <details class="raw">
              <summary>原始字段（{s.raw.length} 列，只读：{s.kind === "main" ? "正在读取" : "切换形态的技能不在这里编辑"}）</summary>
              <table><tbody>{s.raw.map((v, i) => <tr><td class="mono">c{i}</td><td class="mono">{v === "" ? "（空）" : v}</td></tr>)}</tbody></table>
            </details>
          )}
        </article>
      ))}
    </div>
  );
}
