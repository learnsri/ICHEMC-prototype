// Port of services/assets.py: registered project Assets -> safe /media URLs (core helper caches per request).
import type { Ctx } from "../core/app";
export { assetUrl, assetUrlSync } from "../core/app";

export const FALLBACK = "/static/img/fallback.svg";
export const ALLOWED_EXT = new Set([".jpg", ".jpeg", ".png", ".webp"]);

export async function assetIdsByPath(c: Ctx): Promise<Record<string, number>> {
  return Object.fromEntries((await c.q("SELECT id, relative_path FROM assets")).map((r) => [r.relative_path, r.id]));
}
