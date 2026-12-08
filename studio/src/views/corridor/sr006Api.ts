import { get } from "../../api";
import type { Finding, Json } from "../../corridorApi";

export type SrKind = "relic" | "supply";
export type Row = Record<string, Json>;
export type TextPair = { zh: string; en: string };
export type SrTexts = { name: TextPair; desc: TextPair };
export type SrEntry = {
  id: string; kind: SrKind; pointer: string; definition_pointer: string | null;
  entry: Row; definition: Row | null; texts: SrTexts;
  target: string | null; base_price: number | null; findings: Finding[];
};
export type SrCatalog = {
  available: true; revision: number; identity: string; items: SrEntry[]; capacity: Row;
  duplicate_markup_bps: number | null; source_options: string[]; mode_options: string[];
  numeric_fields: string[]; counts: Record<string, number>; findings: Finding[];
  fields: { id: string; domain: string; file: string | null; pointer: string; status: string;
    consumers: Record<string, { reader: string | null; status: string; reason: string | null }> }[];
};

export const getSr006 = () => get<SrCatalog | { available: false; revision: number }>("/api/corridor/sr006");
