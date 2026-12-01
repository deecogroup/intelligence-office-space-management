"use client";

import { apiRequest } from "@/lib/api";

/**
 * TEMPORARY until login exists.
 *
 * The backend reads the tenant from the `X-Tenant-Id` header. Until the tenant comes from
 * the signed-in user, every page uses BeBee's tenant of the seed data
 * (`python -m deeco.modules.parking.seed`). There is no tenant picker: the UI/UX template
 * has none, so the other sample tenant is reached through the API only. Remove this file
 * once the tenant comes from the signed-in user.
 */
export const DEV_TENANT_ID = "b7ac05db-664e-5fad-af7b-6e3812e93557";

/** The tenant every page uses, as `[tenantId]`. */
export function useDevTenant(): readonly [string] {
  return [DEV_TENANT_ID] as const;
}

/** `apiRequest` with the tenant header and a JSON body. */
export function tenantRequest<T>(
  tenantId: string,
  path: string,
  method: "GET" | "POST" | "PATCH" | "PUT" | "DELETE" = "GET",
  body?: unknown,
): Promise<T> {
  return apiRequest<T>(path, {
    method,
    headers: {
      "X-Tenant-Id": tenantId,
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}
