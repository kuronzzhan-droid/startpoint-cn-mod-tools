import { Changeset, CropTemplate, DraftStatus, fileToBase64, get, notifyDraft, post, WriteResult } from "./api";

const URL = "/api/studio/characters/create";
export interface NewIdentity { characterId: string; code: string }
export type GrowthRow = [level: number, hp: number, atk: number];
export interface BaseInput {
  templateId: string;
  identity: {
    rarity: number; element: number; races: string[]; type: number; gender: string; stance: string;
    identity_character_id?: string;
  };
  growth: {
    samples?: GrowthRow[]; levels?: GrowthRow[]; overrides?: GrowthRow[]; extendedOverLimit?: boolean;
  };
  resources?: { pedestal_image?: string };
}
export interface ManaNode {
  slot: number; x: number; y: number; road: string; pedestal: number; parent?: number;
  node_id?: number; ability_slot?: number | null; items: Record<string, number>; mana_cost: number;
}
export interface ManaInput { boards: Record<string, ManaNode[]>; board2Window?: [string, string] }
export interface AwakeningInput {
  awake?: { level: number; hpPerLargeNode: number; atkPerLargeNode: number };
  upskill?: { skillEvolution: string[]; skillLevel: string[] };
  upskillText?: Record<string, string>;
  expectedCosts?: Record<string, number>;
}
export interface PortraitInput {
  layoutCode: string; sources: Record<string, string>; templates: Record<string, CropTemplate>;
}
export interface AuthoringInput {
  base?: BaseInput; skill?: Record<string, unknown>; mana?: ManaInput; awakening?: AwakeningInput;
  text?: { name: string; title: string }; rankText?: boolean; portraits?: PortraitInput;
}
export type AuthoringChangeset = Changeset & {
  characterCreate?: unknown;
  characterAuthoring?: { input: AuthoringInput; progress?: AuthoringInput; progressError?: string };
};
export interface FormalDraft { characterId: string; changeset: AuthoringChangeset; status: DraftStatus }
export interface Template {
  id: string; name: string; code: string; rarity: number; element: number;
}
export interface TemplateCatalog {
  templates: Template[]; genders: Record<string, string>; races: Record<string, string>;
  stances: Record<string, string>; types: Record<string, string>;
  growthCaps: Record<string, number>; manaPaths: string[];
}

export const characterAuthoring = {
  templates: () => get<TemplateCatalog>(URL + "/templates"),
  list: () => get<{ drafts: { characterId: string; code: string; characterCreate?: unknown }[] }>("/api/drafts"),
  reopen: (id: string, signal?: AbortSignal) => get<FormalDraft>(URL + "/" + id, signal),
  preview: (identity: NewIdentity, expectedRevision?: number) =>
    post<{ available: boolean; reasons: string[] }>(URL + "?preview=true", { ...identity, expectedRevision }, { readonly: true }),
  growth: (identity: NewIdentity, base: BaseInput) =>
    post<{ levels: GrowthRow[] }>(URL + "/growth", { ...identity, base }, { readonly: true }),
  save: (identity: NewIdentity, inputs: { [K in keyof AuthoringInput]?: AuthoringInput[K] | null }, expectedRevision?: number) =>
    notifyDraft(identity.characterId, post<FormalDraft>(URL, { ...identity, inputs, expectedRevision, allowIncomplete: true })),
  discard: (id: string, expectedRevision: number) =>
    notifyDraft(id, post<{ discarded: boolean }>(URL + "/" + id + "/discard", { expectedRevision })),
  portrait: async (id: string, form: string, file: File, expectedRevision: number) =>
    post<{ sha256: string; template: CropTemplate; size: [number, number] }>(
      URL + "/" + id + "/portraits/" + form, { png: await fileToBase64(file), expectedRevision }),
  pixels: async (id: string, files: Record<string, File[]>, expectedRevision: number) => {
    const families = Object.fromEntries(await Promise.all(Object.entries(files).map(async ([key, parts]) =>
      [key, await Promise.all(parts.map(fileToBase64))],
    )));
    return notifyDraft(id, post<WriteResult>(URL + "/" + id + "/pixels", { families, expectedRevision }));
  },
};
