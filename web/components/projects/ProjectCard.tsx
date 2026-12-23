"use client";

/**
 * ArchX3D — project card
 * =======================
 * One project, summarised. Used by both `DashboardView` and `ProjectsView` so
 * a project looks and behaves identically wherever it appears.
 *
 * No thumbnail
 * ------------
 * The API has no endpoint that renders a preview image for a project — see
 * `docs/FRONTEND_ARCHITECTURE.md` §12, "Needs a backend change". Showing a
 * generic icon instead of inventing a placeholder photo is the same rule the
 * rest of the product follows: nothing is shown that was not actually
 * measured or produced.
 *
 * Every project opens somewhere
 * ----------------------------
 * A generated project opens in the viewer. One that is not finished opens in
 * the wizard at the step it was left at (`/new?project_id=…`), and one with a
 * build running opens that build's live progress. The card used to link only
 * finished projects, so a project left at the review step could be seen here
 * and never reached again.
 *
 * Hide and delete are different things
 * ------------------------------------
 * "Hide from list" is a preference of this browser: the folder stays on disk.
 * "Delete project" asks the server to remove the folder for good, and is only
 * reflected here once the server has done it.
 */

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  Dialog,
  Field,
  Input,
  Menu,
  MenuItem,
  MenuSeparator,
  StatusBadge,
  statusFromStage,
  useToast,
} from "@/components/ui";
import {
  ClockIcon,
  CubeIcon,
  ImageIcon,
  MoreIcon,
  PinIcon,
  TrashIcon,
} from "@/components/ui/icons";
import type { Project } from "@/hooks/useProjects";
import { projectViewerUrl } from "@/lib/api";
import { formatBytes, formatRelative, pluralise } from "@/lib/format";
import { deleteEverywhere, forget, renameEverywhere, setPinned, touch } from "@/lib/projects";

export interface ProjectCardProps {
  readonly project: Project;
}

export function ProjectCard({ project }: ProjectCardProps) {
  const router = useRouter();
  const { toast } = useToast();

  const [renaming, setRenaming] = useState(false);
  const [nameDraft, setNameDraft] = useState(project.name);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const ready = project.stage === "generated";
  const activeJob = project.manifest?.active_job ?? null;
  const building = activeJob?.kind === "generate";
  const lastJob = project.manifest?.last_job ?? null;
  // The most recent attempt failed and nothing has succeeded since.
  const lastFailed = !activeJob && lastJob?.status === "FAILED";

  // Where the card leads. A missing project leads nowhere.
  const resumeHref = `/new?project_id=${encodeURIComponent(project.id)}`;
  const openHref = project.missing
    ? undefined
    : ready && !activeJob
      ? projectViewerUrl(project.id)
      : resumeHref;
  const openLabel = building
    ? "View build progress"
    : ready && !activeJob
      ? "Open in 3D"
      : "Continue";

  // "missing" (server no longer has it) outranks the stage-derived status —
  // a project that vanished server-side is not usefully described as "Draft".
  const status = project.missing
    ? "failed"
    : activeJob
      ? "running"
      : statusFromStage(project.stage);
  const statusLabel = project.missing
    ? "Not found"
    : activeJob
      ? building
        ? "Building"
        : "Analysing"
      : project.stage === "analysed" || project.stage === "reviewed"
        ? "Ready to review"
        : undefined;

  const openRename = () => {
    setNameDraft(project.name);
    setRenaming(true);
  };

  const commitRename = () => {
    setRenaming(false);
    renameEverywhere(project.id, nameDraft).catch((error: unknown) => {
      toast({
        tone: "warning",
        title: "The new name was not saved with the project",
        description: error instanceof Error ? error.message : String(error),
      });
    });
  };

  const handleOpen = () => {
    if (!openHref) return;
    touch(project.id);
    router.push(openHref);
  };

  const handleDelete = async () => {
    setDeleting(true);
    try {
      await deleteEverywhere(project.id);
      setConfirmDelete(false);
      toast({ tone: "success", title: "Project deleted" });
    } catch (error) {
      setConfirmDelete(false);
      toast({
        tone: "danger",
        title: "The project was not deleted",
        description: error instanceof Error ? error.message : String(error),
      });
    } finally {
      setDeleting(false);
    }
  };

  return (
    <Card
      as="li"
      elevation="raised"
      interactive={openHref !== undefined}
      className="flex flex-col overflow-hidden p-0"
    >
      {openHref ? (
        <Link href={openHref} onClick={() => touch(project.id)} aria-label={`${openLabel}: ${project.name}`}>
          <Preview status={status} />
        </Link>
      ) : (
        <Preview status={status} />
      )}

      <div className="flex flex-1 flex-col gap-2.5 p-4">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            {openHref ? (
              <Link
                href={openHref}
                onClick={() => touch(project.id)}
                className="block truncate text-sm font-semibold text-primary hover:underline"
              >
                {project.name}
              </Link>
            ) : (
              <p className="truncate text-sm font-semibold text-primary">{project.name}</p>
            )}
            <p className="mt-0.5 truncate text-xs text-tertiary">
              {project.dxfName ?? "No plan uploaded"}
            </p>
          </div>

          <div className="flex shrink-0 items-center gap-0.5">
            <Button
              variant="ghost"
              size="sm"
              iconOnly
              aria-label={project.pinned ? "Unpin project" : "Pin project"}
              onClick={() => setPinned(project.id, !project.pinned)}
              className={project.pinned ? "text-accent-text" : undefined}
            >
              <PinIcon />
            </Button>

            <Menu
              trigger={
                <Button variant="ghost" size="sm" iconOnly aria-label={`Actions for ${project.name}`}>
                  <MoreIcon />
                </Button>
              }
            >
              {openHref && (
                <>
                  <MenuItem icon={<CubeIcon />} onSelect={handleOpen}>
                    {openLabel}
                  </MenuItem>
                  {ready && !activeJob && (
                    <MenuItem
                      onSelect={() => {
                        touch(project.id);
                        router.push(resumeHref);
                      }}
                    >
                      Edit and rebuild
                    </MenuItem>
                  )}
                  <MenuSeparator />
                </>
              )}
              <MenuItem onSelect={openRename}>Rename</MenuItem>
              <MenuItem
                icon={<PinIcon />}
                onSelect={() => setPinned(project.id, !project.pinned)}
              >
                {project.pinned ? "Unpin" : "Pin"}
              </MenuItem>
              <MenuSeparator />
              <MenuItem onSelect={() => setConfirmRemove(true)}>Hide from list</MenuItem>
              {!project.missing && (
                <MenuItem
                  destructive
                  icon={<TrashIcon />}
                  onSelect={() => setConfirmDelete(true)}
                >
                  Delete project…
                </MenuItem>
              )}
            </Menu>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <StatusBadge status={status} label={statusLabel} />
          {lastFailed && (
            <Badge tone="danger" title={lastJob?.error ?? undefined}>
              Last {lastJob?.kind === "analyse" ? "analysis" : "build"} failed
            </Badge>
          )}
          {lastFailed && lastJob?.error && (
            <p className="line-clamp-2 basis-full text-2xs text-tertiary">{lastJob.error}</p>
          )}
          {project.imageCount ? (
            <Badge tone="neutral" icon={<ImageIcon />}>
              {pluralise(project.imageCount, "photo")}
            </Badge>
          ) : null}
        </div>

        <div className="mt-auto flex items-center justify-between gap-3 pt-1 text-2xs text-tertiary">
          <span className="inline-flex items-center gap-1" title={project.openedAt}>
            <ClockIcon className="size-3 shrink-0" />
            {formatRelative(project.openedAt)}
          </span>
          <span className="font-mono tabular-nums">{formatBytes(project.bytes)}</span>
        </div>
      </div>

      <Dialog
        open={renaming}
        onOpenChange={setRenaming}
        title="Rename project"
        size="sm"
        footer={
          <>
            <Button variant="ghost" onClick={() => setRenaming(false)}>
              Cancel
            </Button>
            <Button variant="primary" onClick={commitRename} disabled={!nameDraft.trim()}>
              Save
            </Button>
          </>
        }
      >
        <form
          onSubmit={(event) => {
            event.preventDefault();
            commitRename();
          }}
        >
          <Field label="Name">
            <Input
              autoFocus
              value={nameDraft}
              onChange={(event) => setNameDraft(event.target.value)}
              maxLength={80}
            />
          </Field>
        </form>
      </Dialog>

      <ConfirmDialog
        open={confirmRemove}
        onOpenChange={setConfirmRemove}
        title="Hide from list?"
        description="This hides the project from this list. Nothing is deleted: its folder stays on disk, and a direct link still works."
        confirmLabel="Hide"
        destructive={false}
        onConfirm={() => {
          forget(project.id);
          setConfirmRemove(false);
          toast({ tone: "info", title: "Hidden from the list" });
        }}
      />

      <ConfirmDialog
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        title={`Delete “${project.name}”?`}
        description="This permanently deletes the project's folder from this computer: the uploaded drawing and photographs, the reviewed scene, and the generated model, Blender file and video. It cannot be undone."
        confirmLabel="Delete project"
        loading={deleting}
        onConfirm={handleDelete}
      />
    </Card>
  );
}

function Preview({ status }: { status: ReturnType<typeof statusFromStage> }) {
  return (
    <div className="relative aspect-4/3 w-full overflow-hidden bg-sunken">
      <div aria-hidden className="pattern-grid absolute inset-0 opacity-40" />
      <div className="absolute inset-0 flex items-center justify-center">
        <span
          className={
            "flex size-11 items-center justify-center rounded-xl border border-line-subtle bg-surface [&_svg]:size-5 " +
            (status === "complete" ? "text-accent-text" : "text-tertiary")
          }
        >
          <CubeIcon />
        </span>
      </div>
    </div>
  );
}
