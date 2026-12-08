import type { Finding, Validation } from "../../corridorApi";
import type { ValidationReport } from "../../devrunApi";

export const PAGES: [string, string][] = [
  ["relics", "遗物"], ["events", "事件"], ["encounters", "遭遇"], ["characters", "卡池"],
  ["shop", "商店"], ["balance", "平衡"], ["locales", "多语言"], ["run", "跑局"],
];

const entityPages: Record<string, string> = {
  relic: "relics", sr006_relic: "relics", sr006_supply: "relics", sr006: "relics",
  event: "events", event_story: "events", character: "characters", weapon: "weapons", soul: "souls",
  encounter: "encounters", act: "encounters", rules: "balance", locale: "locales",
  element: "characters", shop: "shop",
};
const rolePages: Record<string, string> = {
  sr006: "relics", relics_v6: "relics", effects_v6: "relics", legacy_relics: "relics", legacy_events: "events", modern_events: "events",
  sr005: "encounters", themes: "encounters", legacy_encounters: "encounters", encounter_pool: "encounters",
  tier_table: "characters", soul_catalog: "souls", pool_overlay: "characters", pool_policy: "characters",
  mod_weight: "characters", rules: "balance", locales: "locales", difficulty: "balance", endless: "balance",
};

export function findingLink(finding: Finding): string | null {
  const parts = finding.pointer.split("/").slice(1).map(part => part.replace(/~1/g, "/").replace(/~0/g, "~"));
  const role = parts[1] === "effective_inputs" ? parts[2] : parts[1];
  const shop = finding.entity_type === "shop" || (role === "rules" && parts.includes("shop"));
  const page = shop ? "shop" : entityPages[finding.entity_type ?? ""] ?? rolePages[role];
  if (!page) return null;
  let id = finding.entity_id;
  if (!id && page === "locales" && (parts.at(-2) === "zh" || parts.at(-2) === "en")) {
    id = parts.at(-1) ?? null;
  }
  if (id && finding.entity_type === "event_story") {
    const catalog = { stories: "event_catalog", story_extension: "event_extension",
      event_catalog: "event_catalog", event_extension: "event_extension" }[role];
    id = "story:" + (catalog ? catalog + "/" : "") + id;
  }
  if (id && finding.entity_type === "act") id = "act-" + id;
  const target = id && page !== "shop" && page !== "balance" ? "/" + encodeURIComponent(id) : "";
  return `#/corridor/${page}${target}`;
}

export type CorridorValidationReport = ValidationReport & { inputDigest: string; findings: Finding[] };

export function validationCardReport(report: Validation, elapsed: number): CorridorValidationReport {
  return {
    ok: report.blockers === 0, revision: report.revision, inputDigest: report.input_digest,
    findings: report.findings, timing: { total_ms: elapsed },
    issues: report.findings.map(finding => ({
      table: finding.entity_type ?? "回廊",
      row_key: finding.entity_id ?? "",
      column: finding.pointer,
      error_code: finding.code,
      message: finding.message,
      layer: finding.code === "B-001" ? "L1" : "L2",
    })),
    summary: { tables_checked: 0, rows_checked: 0, l2_checked: 0, dsl_checked: 0,
      assets_checked: 0, l1_issues: 0, l2_issues: report.blockers, l3_issues: 0, target_tables: [] },
  };
}
