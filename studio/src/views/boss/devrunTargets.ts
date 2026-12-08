import type { BossEnemy } from "../../bossApi";

export type BossTarget = { kind: "wave" | "enemy" | "position" | "object" | "behavior"; wave: string; key?: string };

export function encodeBossTarget(target: BossTarget): string {
  return JSON.stringify([target.kind, target.wave, target.key ?? ""]);
}

export function decodeBossTarget(sub?: string): BossTarget | undefined {
  if (!sub) return;
  try {
    const item: unknown = JSON.parse(sub);
    if (Array.isArray(item) && item.length === 3 && item.every((part) => typeof part === "string")
        && ["wave", "enemy", "position", "object", "behavior"].includes(item[0])) {
      return { kind: item[0] as BossTarget["kind"], wave: item[1], key: item[2] || undefined };
    }
  } catch { /* Other deep-link tabs also use sub. */ }
}

export function enemyTargetKey(enemy: BossEnemy): string {
  return JSON.stringify([enemy.mode, enemy.slot, enemy.code]);
}

export function isBossTarget(target: BossTarget | undefined, kind: BossTarget["kind"], wave: string, key?: string): boolean {
  return target?.kind === kind && target.wave === wave && target.key === key;
}
