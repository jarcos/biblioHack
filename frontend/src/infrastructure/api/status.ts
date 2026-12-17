import { z } from "zod";

/**
 * Operating-mode contract: mirrors `StatusResponse` in the FastAPI app
 * (`GET /api/status`). `frozen_since` is set while the project is hibernated
 * (crawler off), which makes availability data stale.
 */
export const StatusSchema = z.object({
  frozen_since: z.string().nullable(),
  semantic_search: z.boolean(),
});

export type Status = z.infer<typeof StatusSchema>;

export async function fetchStatus(apiBaseUrl: string, signal?: AbortSignal): Promise<Status> {
  const url = new URL("/api/status", apiBaseUrl).toString();
  const response = await fetch(url, {
    headers: { Accept: "application/json" },
    ...(signal ? { signal } : {}),
  });
  if (!response.ok) {
    throw new Error(`/api/status returned ${response.status}`);
  }
  return StatusSchema.parse(await response.json());
}
