"use client";

/**
 * ArchX3D — viewer entry point
 * =============================
 * Resolves `?project_id=` / `?job_id=` into a `ViewerSource` and mounts the
 * viewer. Split out from `app/viewer/page.tsx` so the query string can be read
 * client-side with `useSearchParams` — a static-export build has no per-request
 * server to resolve `searchParams` on, so this can no longer be an async
 * Server Component the way it was under a Node server.
 *
 * Two ways in, because there are two pipelines:
 *
 * * `?project_id=…` — the wizard, which builds into a per-project directory.
 * * `?job_id=…`     — the one-shot `/api/generate` run, which writes to the
 *                     shared `output/` directory.
 *
 * Both resolve to a GLB URL and nothing else; the viewer does not care which
 * produced it, and adding a third source means adding a branch here and
 * touching nothing downstream.
 */

import Link from "next/link";
import { useSearchParams } from "next/navigation";

import { ViewerClient } from "@/components/viewer/ViewerClient";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/Feedback";
import { CubeIcon } from "@/components/ui/icons";
import { useProject } from "@/hooks/useProjects";
import { jobModelUrl, projectModelUrl } from "@/lib/api";
import type { ViewerSource } from "@/types/viewer";

export function ViewerPageClient() {
  const searchParams = useSearchParams();
  const projectId = searchParams.get("project_id") || undefined;
  const jobId = searchParams.get("job_id") || undefined;
  const { project } = useProject(projectId ?? null);

  if (!projectId && !jobId) return <MissingSource />;

  const source: ViewerSource = projectId
    ? {
        url: projectModelUrl(projectId),
        projectId,
        label: project?.name ?? "Your project",
      }
    : {
        url: jobModelUrl(jobId!),
        jobId,
        label: "Your model",
      };

  return (
    <ViewerClient
      source={source}
      // Back to *this* project in the wizard — its review, where it can be
      // edited and rebuilt. A bare "/new" opened a blank wizard instead.
      backHref={projectId ? `/new?project_id=${encodeURIComponent(projectId)}` : "/projects"}
      backLabel={projectId ? "Project" : "Projects"}
    />
  );
}

/**
 * Reached by opening `/viewer` with no model to show — a stale bookmark, or a
 * hand-typed URL. Says what is missing and offers the two ways to get a model,
 * rather than 404-ing on a route that legitimately exists.
 */
function MissingSource() {
  return (
    <main className="relative flex min-h-screen items-center justify-center overflow-hidden bg-canvas px-5">
      <div aria-hidden className="pattern-glow pointer-events-none absolute inset-0" />
      <div aria-hidden className="pattern-grid pointer-events-none absolute inset-0" />

      <div className="relative w-full max-w-md">
        <EmptyState
          icon={<CubeIcon />}
          title="No model to show"
          description="The viewer opens a generated building. Open a finished project, or start a new one."
          action={
            <Button asChild variant="primary">
              <Link href="/new">Start a generation</Link>
            </Button>
          }
          secondaryAction={
            <Button asChild variant="secondary">
              <Link href="/projects">Browse projects</Link>
            </Button>
          }
          className="border-line bg-surface/60 backdrop-blur-sm"
        />
      </div>
    </main>
  );
}
