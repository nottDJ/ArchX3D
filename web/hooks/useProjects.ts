"use client";

/**
 * ArchX3D — project hooks
 * =======================
 * React's view of the local registry, joined with live server state.
 *
 * Two-phase load
 * --------------
 * The cached summary renders immediately, then each project is re-fetched and
 * reconciled. That means the dashboard paints instantly from local data and
 * *corrects itself* a moment later, rather than showing a spinner over a list
 * the browser already knows.
 *
 * The alternative — wait for every fetch before painting — makes a page that
 * has all its data feel like it does not.
 */

import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from "react";

import {
  adopt,
  fetchProjectList,
  getServerSnapshot,
  getSnapshot,
  subscribe,
  sync,
  type Project,
  type ProjectList,
  type ProjectRecord,
  type UnreadableProject,
} from "@/lib/projects";

/** How often the list is read again while something is running or unreachable. */
const BUSY_REFRESH_MS = 4000;

export interface UseProjects {
  projects: Project[];
  /** True until the first answer (or failure) from the backend. */
  loading: boolean;
  /** Set when the backend could not be reached at all. */
  offline: boolean;
  /** Folders on disk that could not be read as projects, and why. */
  unreadable: readonly UnreadableProject[];
  refresh: () => void;
}

/**
 * Every project, from the one request that lists what is on disk.
 *
 * The list is the authority on which projects exist and what state they are
 * in, so it is also all that is asked for: this used to follow it with one
 * request per project, and to show "No projects yet" until those came back.
 *
 * It is read again when the window regains focus, and every few seconds while
 * a project has a job running or the backend is not answering, so a card does
 * not go on saying "Building" after the build has finished.
 */
export function useProjects(): UseProjects {
  const records = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);

  const [listed, setListed] = useState<ProjectList | null>(null);
  const [loading, setLoading] = useState(true);
  const [offline, setOffline] = useState(false);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    fetchProjectList(controller.signal)
      .then((list) => {
        adopt(list.projects);
        for (const manifest of list.projects) sync(manifest);
        setListed(list);
        setOffline(false);
        setLoading(false);
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        setOffline(true);
        setLoading(false);
      });
    return () => controller.abort();
  }, [nonce]);

  const refresh = useCallback(() => setNonce((n) => n + 1), []);

  const busy = listed?.projects.some((manifest) => manifest.active_job) ?? false;
  useEffect(() => {
    window.addEventListener("focus", refresh);
    const timer = busy || offline ? setInterval(refresh, BUSY_REFRESH_MS) : undefined;
    return () => {
      window.removeEventListener("focus", refresh);
      clearInterval(timer);
    };
  }, [busy, offline, refresh]);

  const projects = useMemo<Project[]>(() => {
    const byId = new Map(listed?.projects.map((manifest) => [manifest.project_id, manifest]));
    const damaged = new Set(listed?.unreadable.map((entry) => entry.project_id));
    return records
      .filter((record) => !damaged.has(record.id))
      .map((record) => {
        const manifest = byId.get(record.id) ?? null;
        return {
          ...record,
          manifest,
          synced: listed !== null,
          // Gone only if the server answered and did not have it.
          missing: listed !== null && !offline && manifest === null,
          stage: manifest?.stage ?? record.stage,
        };
      });
  }, [records, listed, offline]);

  return { projects, loading, offline, unreadable: listed?.unreadable ?? NONE, refresh };
}

const NONE: readonly UnreadableProject[] = [];

/** One project, for a detail view. */
export function useProject(id: string | null): {
  project: Project | null;
  loading: boolean;
} {
  const { projects, loading } = useProjects();
  const project = useMemo(
    () => (id ? (projects.find((candidate) => candidate.id === id) ?? null) : null),
    [projects, id],
  );
  return { project, loading };
}

/**
 * Aggregate figures for the dashboard.
 *
 * Every number here is derived from manifests the server returned. Nothing is
 * estimated, and `bytes` counts only what was actually uploaded — the
 * generated `.blend` and `.glb` live server-side and are not reported by any
 * endpoint, so they are excluded rather than guessed at. The dashboard labels
 * the figure "Uploaded" for exactly that reason.
 */
export function useProjectStats(projects: readonly Project[]) {
  return useMemo(() => {
    let bytes = 0;
    let images = 0;
    let ready = 0;
    let inProgress = 0;

    for (const project of projects) {
      bytes += project.bytes ?? 0;
      images += project.imageCount ?? 0;
      if (project.stage === "generated") ready += 1;
      else inProgress += 1;
    }

    return { total: projects.length, ready, inProgress, images, bytes };
  }, [projects]);
}

export type { Project, ProjectRecord };
