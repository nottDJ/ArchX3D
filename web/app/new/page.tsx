import type { Metadata } from "next";
import { Suspense } from "react";

import { Wizard } from "@/components/wizard/Wizard";

/**
 * `/new` — the generation wizard. `/new?project_id=…` reopens a stored project.
 *
 * Five steps: upload the DXF, optionally add reference images, review what
 * was reconstructed, generate, then open the result. The review step exists
 * so the user sees the reconstruction *before* spending render time on it.
 *
 * Suspense boundary because the wizard reads `useSearchParams`; without one
 * the whole route deopts to client-side rendering at build time.
 */

export const metadata: Metadata = {
  title: "New generation — ArchX3D",
  description: "Turn a DXF floor plan and reference images into a 3D model.",
};

export default function NewProjectPage() {
  return (
    <Suspense>
      <Wizard />
    </Suspense>
  );
}
