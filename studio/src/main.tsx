import { lazyView } from "./lazyView";
import { ReadActivity } from "./views/Loading";
import { render } from "preact";
import { useEffect, useState } from "preact/hooks";
import { api, get, Meta } from "./api";
import { href, useRoute } from "./router";
import { Drawer } from "./views/common";
import { ClientProfilePicker } from "./views/ClientProfile";
import "./styles.css";
import "./m4.css";
import "./workshop.css";
import "./profile.css";

const CharacterList = lazyView(() => import("./views/CharacterList"), "CharacterList");
const CharacterDetailView = lazyView(() => import("./views/CharacterDetail"), "CharacterDetailView");
const BossWorkshop = lazyView(() => import("./views/boss/BossWorkshop"), "BossWorkshop");
const WeaponWorkshop = lazyView(() => import("./views/weapons/WeaponWorkshop"), "WeaponWorkshop");
const CharacterCreate = lazyView(() => import("./views/CharacterCreate"), "CharacterCreate");
const CharacterCloneWizard = lazyView(() => import("./views/CharacterClone"), "CharacterCloneWizard");
const BalanceImport = lazyView(() => import("./views/BalanceImport"), "BalanceImport");
const ToolsPanel = lazyView(() => import("./views/IdTools"), "ToolsPanel");
const PatchManager = lazyView(() => import("./views/PatchManager"), "PatchManager");
const ScratchDetail = lazyView(() => import("./views/ScratchView"), "ScratchDetail");
const ScratchList = lazyView(() => import("./views/ScratchView"), "ScratchList");
const LookupPanel = lazyView(() => import("./views/LookupPanel"), "LookupPanel");
const OpeningConsole = lazyView(() => import("./views/OpeningConsole"), "OpeningConsole");
const Corridor = lazyView(() => import("./views/corridor/Corridor"), "Corridor");

type Freshness = { loaded: string; latest: string | null; stale: boolean; error?: string };
type Doctor = { items: { id: string; status: "ok" | "info" | "warn" | "fail"; current: string; fix: string }[] };

function App() {
  const route = useRoute();
  const [meta, setMeta] = useState<Meta | null>(null);
  const [metaError, setMetaError] = useState<string | null>(null);
  const [lookupOpen, setLookupOpen] = useState(false);
  const [toolsOpen, setToolsOpen] = useState(false);
  const [freshness, setFreshness] = useState<Freshness | null>(null);
  const [doctor, setDoctor] = useState<Doctor | null>(null);
  const doctorIssues = doctor?.items.filter((item) => item.status !== "ok" && item.status !== "info") ?? [];

  useEffect(() => {
    api.meta().then(setMeta, (e: Error) => setMetaError(e.message));
  }, []);

  useEffect(() => {
    const check = () => {
      get<Freshness>("/api/studio/freshness").then(setFreshness, () => setFreshness(null));
    };
    check();
    const timer = window.setInterval(check, 60_000);
    get<Doctor>("/api/studio/doctor").then(setDoctor, () => setDoctor(null));
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setLookupOpen(false);
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setLookupOpen((open) => !open);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div class={"app" + (lookupOpen ? " with-lookup" : "")}>
      <header class="topbar">
        <a class="brand" href="#/content/characters">编辑台</a>
        <nav class="works" aria-label="一级工作">
          <a class={route.work === "content" ? "active" : ""} href="#/content/characters">编辑内容</a>
          <a class={route.work === "patches" ? "active" : ""} href="#/patches">补丁管理</a>
          <a class={route.work === "opening" ? "active" : ""} href="#/opening">开服台</a>
          <a class={route.work === "corridor" ? "active" : ""} href="#/corridor/overview">深渊回廊</a>
        </nav>
        <div class="topbar-right">
          <ClientProfilePicker />
          <button class={"lookup-toggle" + (toolsOpen ? " on" : "")} onClick={() => setToolsOpen(!toolsOpen)}
            title="链视图、ID 占用查询、下一个资源版本">
            工具
          </button>
          <button class={"lookup-toggle" + (lookupOpen ? " on" : "")} onClick={() => setLookupOpen(!lookupOpen)}
            title="随时可用的词条速查（Ctrl+K）">
            词条速查
          </button>
        </div>
      </header>
      <div class="context-bar">
        <span title={meta ? `技术细节：kulo active 补丁链之后再叠加 ${meta.source.extraZips.length} 个补丁 ZIP`
          + (meta.source.chain ? `（按补丁链清单 ${meta.source.chain.manifest} 找到 ${meta.source.chain.resolved} 个）` : "") : ""}>
          当前内容：<strong>{meta?.source.view ?? "测试服"}</strong>
          {meta ? <> · 资源版本 {meta.source.version}</> : null}
          {meta?.source.baseVersion ? <span class="muted"> · 基线 {meta.source.baseVersion} → 链终点 {String(meta.source.tip)}</span> : null}
        </span>
        {meta?.source.extraZips.length ? (
          <span class="pill" title={meta.source.extraZips.join("\n")}>额外 ZIP {meta.source.extraZips.length}</span>
        ) : null}
        <span class="pill draftable" title="只写草稿（work/studio-drafts）和本机交付目录（work/studio-deliveries）；不改测试服、不发布、不写游戏数据">只写草稿</span>
        {meta?.source.chain?.missing.length ? (
          <span class="error-text">补丁链缺 {meta.source.chain.missing.length} 个 ZIP，视图不完整</span>
        ) : null}
        {freshness?.stale ? (
          <span class="error-text" title="补丁链已前进；这时生成交付会被拒绝，重启后才会读到新版本">
            补丁链已到 {freshness.latest}，这里还是 {freshness.loaded}，请重启编辑台
          </span>
        ) : null}
        {doctorIssues.length ? (
          <span class="pill readonly" title={doctorIssues.map((item) => `${item.id}：${item.current}\n修复：${item.fix}`).join("\n\n")}>
            环境 {doctor!.items.length - doctorIssues.length}/{doctor!.items.length} 项就绪
          </span>
        ) : null}
        <ReadActivity />
        {metaError ? <span class="error-text">后端不可用：{metaError}</span> : null}
      </div>
      {route.work === "content" ? (
        <div class="workshop-tabs" role="tablist" aria-label="工坊">
          <a role="tab" class={route.shop === "characters" ? "active" : ""} href={href({ work: "content", shop: "characters" })}>
            角色工坊
          </a>
          <a role="tab" class={route.shop === "scratch" ? "active" : ""} href={href({ work: "content", shop: "scratch" })}>
            草稿角色
          </a>
          <a role="tab" class={route.shop === "boss" ? "active" : ""} href={href({ work: "content", shop: "boss" })}>
            BOSS工坊
          </a>
          <a role="tab" class={route.shop === "weapons" ? "active" : ""} href={href({ work: "content", shop: "weapons" })}>
            武器工坊
          </a>
        </div>
      ) : null}
      <div class="layout">
        <main class="main">
          {route.work === "corridor" ? (
            <Corridor key={route.page ?? "overview"} page={route.page ?? "overview"} id={route.id} />
          ) : route.work === "opening" ? (
            <OpeningConsole />
          ) : route.work === "patches" ? (
            <PatchManager archive={route.archive} />
          ) : route.shop === "boss" ? (
            <BossWorkshop quest={route.quest} tab={route.tab} sub={route.sub} wizard={route.wizard} source={route.source} />
          ) : route.shop === "weapons" ? (
            <WeaponWorkshop key={route.id ?? "list"} id={route.id} tab={route.tab} sub={route.sub} />
          ) : route.shop === "scratch" ? (
            route.id ? <ScratchDetail key={route.id} id={route.id} tab={route.tab} sub={route.sub} /> : <ScratchList />
          ) : route.shop === "characters" && route.balance ? (
            <BalanceImport />
          ) : route.shop === "characters" && route.create ? (
            <CharacterCreate id={route.id} initialStep={route.tab} />
          ) : route.shop === "characters" && route.clone ? (
            <CharacterCloneWizard key={route.source ?? ""} source={route.source} />
          ) : route.id ? (
            <CharacterDetailView key={route.id} id={route.id} tab={route.tab} sub={route.sub} />
          ) : (
            <CharacterList />
          )}
        </main>
        {toolsOpen ? <Drawer title="工具" onClose={() => setToolsOpen(false)}><ToolsPanel /></Drawer> : null}
        {lookupOpen ? <LookupPanel onClose={() => setLookupOpen(false)} context={route.work === "content" && route.shop === "characters" ? route.id : undefined} /> : null}
      </div>
    </div>
  );
}

render(<App />, document.getElementById("app")!);
