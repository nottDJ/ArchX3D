/**
 * ArchX3D — unapplied review edits, kept between visits
 * =====================================================
 * Edits made in the review step live in the page until Apply sends them. This
 * stores them in the browser as they are made, one draft per project.
 *
 * A draft belongs to the exact scene it was made on: it names objects by id,
 * and after another analysis the same id can be a different chair. The scene's
 * fingerprint is stored with it, and a draft for any other scene is dropped.
 */

import type { EditorDoc } from "./editor";
import type { ReviewPayload } from "./wizard";

const PREFIX = "archx3d.review-draft.";

/** Identifies the scene a review shows, by what it contains and where. */
export function reviewFingerprint(review: ReviewPayload): string {
  let hash = 5381;
  const add = (text: string) => {
    for (let i = 0; i < text.length; i += 1) hash = (hash * 33 + text.charCodeAt(i)) | 0;
  };
  for (const room of review.rooms) {
    add(`${room.id}:${room.room_type}:${room.area.toFixed(2)};`);
    for (const o of room.objects) {
      add(`${o.id}:${o.category}:${o.position.x.toFixed(3)},${o.position.y.toFixed(3)};`);
    }
    for (const light of room.lights) add(`${light.id}:${light.kind};`);
  }
  return (hash >>> 0).toString(36);
}

function storage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

export function saveDraft(projectId: string, review: ReviewPayload, doc: EditorDoc): void {
  try {
    storage()?.setItem(
      PREFIX + projectId,
      JSON.stringify({ scene: reviewFingerprint(review), doc }),
    );
  } catch {
    // Storage full or blocked: the edits are still in the page, as before.
  }
}

export function loadDraft(projectId: string, review: ReviewPayload): EditorDoc | null {
  try {
    const raw = storage()?.getItem(PREFIX + projectId);
    if (!raw) return null;
    const draft = JSON.parse(raw) as { scene?: string; doc?: EditorDoc };
    if (draft.doc && draft.scene === reviewFingerprint(review)) return draft.doc;
  } catch {
    // Unreadable: treated as no draft.
  }
  clearDraft(projectId);
  return null;
}

export function clearDraft(projectId: string): void {
  try {
    storage()?.removeItem(PREFIX + projectId);
  } catch {
    // Nothing to clear.
  }
}
