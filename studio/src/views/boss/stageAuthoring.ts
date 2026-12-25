import type { StageOperation, StageRead, StageRequest } from "../../bossApi";

export type StageTab = "overview" | "encounter" | "terrain" | "behavior" | "rewards" | "shop" | "params";

export function stageRequest(
  draft: StageRead, operation: StageOperation, spec: Record<string, unknown>,
): StageRequest {
  return { operation, expectedRevision: draft.changeset.revision, spec };
}

export function moveWave(order: string[], from: number, offset: -1 | 1) {
  const to = from + offset;
  if (from < 0 || from >= order.length || to < 0 || to >= order.length) return order;
  const next = order.slice();
  [next[from], next[to]] = [next[to], next[from]];
  return next;
}

export function stageLocation(rule: string, logical: string, path: (string | number)[]) {
  const key = path.join("/");
  const leaf = logical.split("/").pop() ?? "";
  let tab: Exclude<StageTab, "overview">;
  if (rule === "boss.stage-phase-positions" || key.startsWith("references") ||
      rule.startsWith("boss.stage-objects") || /terrain|^field\./.test(leaf)) tab = "terrain";
  else if (rule.startsWith("boss.stage-phase") || /routine|state|esdl|action_dsl/.test(leaf)) tab = "behavior";
  else if (rule === "boss.stage-rewards" || /reward|item_ids/.test(leaf)) tab = "rewards";
  else if (rule === "boss.stage-shop" || /shop/.test(leaf)) tab = "shop";
  else if (rule.startsWith("boss.stage-encounter") || /zone|field_data|boss|zako/.test(leaf) && !leaf.includes("quest")) tab = "encounter";
  else if (rule === "boss.stage-practice" || rule === "boss.stage-activity" || /quest|event/.test(leaf)) tab = "params";
  else return null;
  return { tab, key };
}
