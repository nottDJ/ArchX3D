import { Alert } from "@/components/ui";
import type { UnreadableProject } from "@/lib/projects";
import { pluralise } from "@/lib/format";

/** What the project list could not show, and why. */
export function ListNotices({
  offline,
  unreadable,
}: {
  readonly offline: boolean;
  readonly unreadable: readonly UnreadableProject[];
}) {
  return (
    <>
      {offline && (
        <Alert tone="warning" title="ArchX3D's engine is not answering">
          Your projects are safe on disk. This page tries again every few seconds; if it does
          not recover, close ArchX3D and open it again.
        </Alert>
      )}
      {unreadable.length > 0 && (
        <Alert
          tone="warning"
          title={`${pluralise(unreadable.length, "project")} could not be read`}
        >
          <p>
            The files are still in your projects folder; Settings shows where that is. Their
            project information is damaged, so they cannot be opened.
          </p>
          <ul className="mt-1.5 space-y-0.5 font-mono text-xs">
            {unreadable.map((entry) => (
              <li key={entry.project_id} title={entry.reason}>
                {entry.project_id}
              </li>
            ))}
          </ul>
        </Alert>
      )}
    </>
  );
}
