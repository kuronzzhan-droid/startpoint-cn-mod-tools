import type { ValidationIssue } from "../../devrunApi";

const BASE_COLUMNS: Record<string, string> = {
  "0": "identity.code", "2": "base.rarity", "3": "base.element", "4": "base.races",
  "6": "base.type", "7": "base.gender", "26": "base.stance", "28": "base.pedestal",
};
const MANA_COLUMNS: Record<string, Record<string, string>> = {
  mana_board: { "1": "x", "2": "y", "3": "road", "4": "pedestal", "5": "parent" },
  mana_node: { "2": "items", "3": "items", "4": "mana_cost" },
};

export function authoringIssue(issue: ValidationIssue, id: string): { step: string; field: string } | null {
  const table = issue.table.split("/").pop()?.replace(/\.orderedmap$/, "") ?? "";
  const keyParts = issue.row_key.replace(/\[(\d+)\]$/, "").split("/");
  const column = /^c?(\d+)$/.exec(issue.column.trim())?.[1];
  const characterRows = ["character", "character_status", "character_text", "mana_board2_open_condition", "character_awake_status"];
  if (characterRows.includes(table) && keyParts[0] && keyParts[0] !== id) return null;
  if (table === "character") {
    const field = column && BASE_COLUMNS[column] || "base.template";
    return { step: field === "identity.code" ? "identity" : "base", field };
  }
  if (table === "character_status") {
    const level = keyParts[0] === id ? keyParts[1] : undefined;
    const stat = column === "0" ? ".hp" : column === "1" ? ".atk" : "";
    return { step: "base", field: level ? "growth." + level + stat : "growth" };
  }
  if (table === "mana_board" || table === "mana_node") {
    let board = keyParts[0] === id ? keyParts[1] : undefined;
    let slot = keyParts[0] === id ? keyParts[2] : undefined;
    const tail = Number(keyParts.at(-1));
    const offset = tail - Number(id) * 2000;
    if (offset > 200 && offset < 600 && Number.isInteger(offset)) {
      board = String(Math.floor(offset / 200));
      slot = String(offset % 200);
    }
    if (!board && keyParts[0] && keyParts[0] !== id) return null;
    const field = ["mana", board, slot, slot && column ? MANA_COLUMNS[table][column] : undefined].filter(Boolean).join(".");
    return { step: "mana", field };
  }
  if (table === "mana_board2_open_condition") {
    return { step: "mana", field: column === "0" || column === "1" ? "mana.window." + column : "mana.2" };
  }
  if (table === "character_awake_status" || table === "mana_node_awake") {
    return { step: "mana", field: table !== "character_awake_status" ? "awake"
      : column === "0" ? "awake.hpPerLargeNode" : column === "1" ? "awake.atkPerLargeNode" : "awake" };
  }
  if (table === "character_text" && (column === "0" || column === "3")) {
    return { step: "text", field: column === "0" ? "text.name" : "text.title" };
  }
  return null;
}
