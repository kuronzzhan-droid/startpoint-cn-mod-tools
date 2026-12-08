// Custom 3×2 party + 3 weapons + 3 ability souls modal (drag-and-drop swap, level & mana board).
import { useEffect, useMemo, useState } from "preact/hooks";
import { api, CharacterSummary } from "../../api";
import {
  cloneParty, DevBattleCharacterSpec, DevBattleEquipmentSpec, DevBattlePartySpec,
} from "../../devrunApi";
import { weapons, WeaponListItem } from "../../weaponApi";
import { Avatar, ElementBadge } from "../common";

type SlotRef =
  | { kind: "main"; index: number }
  | { kind: "unison"; index: number }
  | { kind: "equip"; index: number }
  | { kind: "soul"; index: number };

function charAt(party: DevBattlePartySpec, kind: "main" | "unison", index: number): DevBattleCharacterSpec | null {
  const arr = kind === "main" ? party.characters : party.unison_characters;
  return arr[index] ?? null;
}

function setCharAt(
  party: DevBattlePartySpec,
  kind: "main" | "unison",
  index: number,
  val: DevBattleCharacterSpec | null,
): DevBattlePartySpec {
  const next = cloneParty(party);
  const arr = kind === "main" ? next.characters : next.unison_characters;
  while (arr.length < 3) arr.push(null);
  arr[index] = val;
  return next;
}

function defaultCharSpec(id: number): DevBattleCharacterSpec {
  return { id, level: 100, evolution_level: 1, over_limit_step: 4, mana_node_ids: "all", awake: true };
}

export function TeamEditorModal({
  party,
  currentCharacterId,
  currentLevelCap = 100,
  onSave,
  onClose,
}: {
  party: DevBattlePartySpec;
  currentCharacterId?: string;
  currentLevelCap?: number;
  onSave: (party: DevBattlePartySpec) => void;
  onClose: () => void;
}) {
  const [draft, setDraft] = useState<DevBattlePartySpec>(() => cloneParty(party));
  const [chars, setChars] = useState<CharacterSummary[]>([]);
  const [weaponList, setWeaponList] = useState<WeaponListItem[]>([]);
  const [picking, setPicking] = useState<SlotRef | null>(null);
  const [query, setQuery] = useState("");
  const [dragFrom, setDragFrom] = useState<{ kind: "main" | "unison"; index: number } | null>(null);
  const [dragOver, setDragOver] = useState<string | null>(null);

  useEffect(() => {
    api.characters().then((r) => setChars(r.characters), () => setChars([]));
    weapons.list({ limit: 500 }).then((r) => setWeaponList(r.items), () => setWeaponList([]));
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (picking) setPicking(null);
        else onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [picking, onClose]);

  const charById = useMemo(() => new Map(chars.map((c) => [c.id, c])), [chars]);
  const weaponById = useMemo(() => new Map(weaponList.map((w) => [w.id, w])), [weaponList]);

  const filteredChars = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = chars.filter((c) => /^\d+$/.test(c.id));
    if (!q) return list.slice(0, 60);
    return list.filter((c) =>
      c.id.includes(q) || c.name.toLowerCase().includes(q)
      || (c.title || "").toLowerCase().includes(q) || c.element.includes(q),
    ).slice(0, 60);
  }, [chars, query]);

  const filteredWeapons = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return weaponList.slice(0, 60);
    return weaponList.filter((w) => w.id.includes(q) || w.name.toLowerCase().includes(q)).slice(0, 60);
  }, [weaponList, query]);

  const swapSlots = (a: { kind: "main" | "unison"; index: number }, b: { kind: "main" | "unison"; index: number }) => {
    if (a.kind === b.kind && a.index === b.index) return;
    const va = charAt(draft, a.kind, a.index);
    const vb = charAt(draft, b.kind, b.index);
    let next = setCharAt(draft, a.kind, a.index, vb);
    next = setCharAt(next, b.kind, b.index, va);
    setDraft(next);
  };

  const renderCharSlot = (kind: "main" | "unison", index: number) => {
    const spec = charAt(draft, kind, index);
    const info = spec ? charById.get(String(spec.id)) : undefined;
    const slotKey = `${kind}-${index}`;
    const isCurrent = Boolean(currentCharacterId && spec && String(spec.id) === currentCharacterId);
    const levelCap = isCurrent ? currentLevelCap : 100;
    const manaVal = typeof spec?.mana_node_ids === "string" ? spec.mana_node_ids : "all";

    return (
      <div
        key={slotKey}
        class={
          "devrun-slot-card"
          + (dragFrom?.kind === kind && dragFrom.index === index ? " dragging" : "")
          + (dragOver === slotKey ? " drag-over" : "")
        }
        draggable
        onDragStart={() => setDragFrom({ kind, index })}
        onDragEnd={() => { setDragFrom(null); setDragOver(null); }}
        onDragOver={(e) => { e.preventDefault(); setDragOver(slotKey); }}
        onDragLeave={() => { if (dragOver === slotKey) setDragOver(null); }}
        onDrop={(e) => {
          e.preventDefault();
          if (dragFrom) swapSlots(dragFrom, { kind, index });
          setDragFrom(null);
          setDragOver(null);
        }}
      >
        <div class="devrun-slot-head">
          <strong>{kind === "main" ? `主位 ${index + 1}` : `协力 ${index + 1}`}</strong>
          {isCurrent ? <span class="tag">当前角色</span> : null}
          <span class="spacer" />
          {spec && !isCurrent ? (
            <button type="button" class="devrun-text-btn" onClick={() => setDraft(setCharAt(draft, kind, index, null))}>
              清空
            </button>
          ) : null}
        </div>
        <button
          type="button"
          class="devrun-slot-char"
          onClick={() => { setPicking({ kind, index }); setQuery(""); }}
          title="点击选择角色；拖动整格可换位"
        >
          {spec ? (
            <>
              <Avatar id={String(spec.id)} element={info?.element ?? "—"} size={28} />
              <div class="char-main">
                <div class="char-name small">{info?.name ?? `#${spec.id}`}</div>
                <div class="muted small mono">{spec.id}</div>
              </div>
            </>
          ) : (
            <span class="muted small">+ 选择角色</span>
          )}
        </button>
        {spec ? (
          <div class="devrun-slot-controls">
            <label class="small muted">Lv</label>
            <input
              type="number"
              min={1}
              max={levelCap}
              value={spec.level ?? 100}
              onInput={(e) => {
                const lv = Math.max(1, Math.min(levelCap, Number((e.target as HTMLInputElement).value) || 1));
                setDraft(setCharAt(draft, kind, index, { ...spec, level: lv }));
              }}
            />
            <select
              aria-label="玛纳板"
              value={manaVal}
              onChange={(e) => {
                const val = (e.target as HTMLSelectElement).value as "all" | "board1" | "none";
                setDraft(setCharAt(draft, kind, index, { ...spec, mana_node_ids: val }));
              }}
            >
              <option value="all">玛纳全点</option>
              <option value="board1">一板</option>
              <option value="none">不点</option>
            </select>
          </div>
        ) : null}
      </div>
    );
  };

  const renderEquipSlot = (kind: "equip" | "soul", index: number) => {
    const id = kind === "equip"
      ? draft.equipments[index]?.id ?? null
      : draft.ability_soul_ids[index] ?? null;
    const info = id ? weaponById.get(String(id)) : undefined;
    return (
      <div class="devrun-slot-card" key={`${kind}-${index}`}>
        <div class="devrun-slot-head">
          <span class="muted">{kind === "equip" ? `武器 ${index + 1}` : `魂珠 ${index + 1}`}</span>
          <span class="spacer" />
          {id ? (
            <button
              type="button"
              class="devrun-text-btn"
              onClick={() => {
                const next = cloneParty(draft);
                if (kind === "equip") next.equipments[index] = null;
                else next.ability_soul_ids[index] = null;
                setDraft(next);
              }}
            >
              清空
            </button>
          ) : null}
        </div>
        <button
          type="button"
          class="devrun-slot-char"
          onClick={() => { setPicking({ kind, index }); setQuery(""); }}
        >
          {id ? (
            <div class="char-main">
              <div class="char-name small">{info?.name ?? `#${id}`}</div>
              <div class="muted small mono">{id}</div>
            </div>
          ) : (
            <span class="muted small">+ 选择{kind === "equip" ? "武器" : "魂珠"}</span>
          )}
        </button>
      </div>
    );
  };

  return (
    <div class="devrun-modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div class="devrun-modal modal" role="dialog" aria-modal="true" aria-label="自定义队伍">
        <div class="devrun-modal-head">
          <h3>自定义队伍</h3>
          <span class="small muted">3 主位 × 3 协力位（可拖动换位）+ 3 武器 + 3 魂珠</span>
          <span class="spacer" />
          <button type="button" class="ghost" onClick={onClose}>关闭</button>
        </div>

        <div class="devrun-team-grid">
          {[0, 1, 2].map((i) => renderCharSlot("main", i))}
          {[0, 1, 2].map((i) => renderCharSlot("unison", i))}
        </div>

        <div class="devrun-team-grid">
          {[0, 1, 2].map((i) => renderEquipSlot("equip", i))}
          {[0, 1, 2].map((i) => renderEquipSlot("soul", i))}
        </div>

        {picking ? (
          <div class="devrun-picker-box">
            <div class="devrun-modal-head">
              <strong>
                选择{picking.kind === "main" ? `主位 ${picking.index + 1}` : picking.kind === "unison" ? `协力 ${picking.index + 1}` : picking.kind === "equip" ? `武器 ${picking.index + 1}` : `魂珠 ${picking.index + 1}`}
              </strong>
              <input
                type="text"
                placeholder="输入名称或 ID 筛选……"
                value={query}
                onInput={(e) => setQuery((e.target as HTMLInputElement).value)}
                style={{ flex: 1 }}
              />
              <button type="button" class="ghost" onClick={() => setPicking(null)}>取消选择</button>
            </div>
            {picking.kind === "main" || picking.kind === "unison" ? (
              <div class="devrun-picker-list">
                {filteredChars.map((c) => (
                  <button
                    type="button"
                    key={c.id}
                    class="devrun-picker-item"
                    onClick={() => {
                      const prev = charAt(draft, picking.kind as "main" | "unison", picking.index);
                      const spec: DevBattleCharacterSpec = prev
                        ? { ...prev, id: Number(c.id) }
                        : defaultCharSpec(Number(c.id));
                      setDraft(setCharAt(draft, picking.kind as "main" | "unison", picking.index, spec));
                      setPicking(null);
                    }}
                  >
                    <Avatar id={c.id} element={c.element} size={24} />
                    <ElementBadge element={c.element} />
                    <span class="char-name">{c.name}</span>
                  </button>
                ))}
              </div>
            ) : (
              <div class="devrun-picker-list">
                {filteredWeapons.map((w) => (
                  <button
                    type="button"
                    key={w.id}
                    class="devrun-picker-item"
                    onClick={() => {
                      const next = cloneParty(draft);
                      if (picking.kind === "equip") {
                        const eq: DevBattleEquipmentSpec = { id: Number(w.id), level: 5, enhancement: 0 };
                        next.equipments[picking.index] = eq;
                      } else {
                        next.ability_soul_ids[picking.index] = Number(w.id);
                      }
                      setDraft(next);
                      setPicking(null);
                    }}
                  >
                    <span class="char-name">{w.name}</span>
                    <span class="mono small muted">{w.id}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        ) : null}

        <div class="devrun-actions" style={{ justifyContent: "flex-end" }}>
          <button type="button" onClick={onClose}>取消</button>
          <button type="button" class="primary" onClick={() => onSave(draft)}>应用队伍</button>
        </div>
      </div>
    </div>
  );
}
