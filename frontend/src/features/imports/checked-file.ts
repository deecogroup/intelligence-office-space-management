import { ApiError, SIGNED_OUT_EVENT } from "@/lib/api";
import type { CellEdit } from "./row-editor";
import type { SheetKind } from "./types";

/**
 * Download the uploaded file with a Status and a Messages column on each checked row
 * (`POST /v1/imports/report`, #79), so staff can fix the rows with errors in Excel. Cells
 * corrected on the check screen are written into it too.
 * Nothing is saved: the server only checks the file again.
 */
export async function downloadCheckedFile(
  tenantId: string,
  file: File,
  kind: SheetKind | null,
  edits: CellEdit[] = [],
) {
  const body = new FormData();
  body.append("file", file);
  if (edits.length) body.append("edits", JSON.stringify(edits));
  const query = kind ? `?kind=${kind}` : "";
  const response = await fetch(`/api/v1/imports/report${query}`, {
    method: "POST",
    headers: { "X-Tenant-Id": tenantId },
    body,
  });
  if (response.status === 401) window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
  if (!response.ok) {
    const error = (await response.json().catch(() => ({}))) as { detail?: unknown };
    throw new ApiError(response.status, typeof error.detail === "string" ? error.detail : "");
  }
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = fileName(response.headers.get("Content-Disposition"), file.name);
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

/** The name the server gave ("<name> - checked.xlsx"), or one made from the upload's. */
function fileName(disposition: string | null, uploaded: string) {
  const encoded = disposition?.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  if (encoded) return decodeURIComponent(encoded);
  return `${uploaded.replace(/\.xlsx$/i, "")} - checked.xlsx`;
}
