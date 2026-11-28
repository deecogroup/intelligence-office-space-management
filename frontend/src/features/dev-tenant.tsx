"use client";

import { Select, Typography } from "antd";
import { useSyncExternalStore } from "react";
import { apiRequest } from "@/lib/api";

/**
 * TEMPORARY until login exists.
 *
 * The backend reads the tenant from the `X-Tenant-Id` header. These are the fictional
 * tenants of the seed data (`python -m deeco.modules.parking.seed`). Remove this file once
 * the tenant comes from the signed-in user.
 */
export const DEV_TENANTS = [
  { id: "b7ac05db-664e-5fad-af7b-6e3812e93557", name: "BeBee (sample data)" },
  { id: "cee0cde3-a748-5c8b-972c-748e6f0823a0", name: "Tenant B (sample data)" },
];

const STORAGE_KEY = "deeco.devTenant";
const listeners = new Set<() => void>();

function subscribe(listener: () => void) {
  listeners.add(listener);
  window.addEventListener("storage", listener);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

function readTenant() {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    return DEV_TENANTS.some((t) => t.id === stored) ? stored! : DEV_TENANTS[0].id;
  } catch {
    return DEV_TENANTS[0].id;
  }
}

function writeTenant(id: string) {
  try {
    window.localStorage.setItem(STORAGE_KEY, id);
  } catch {
    // Private mode: the choice lasts until reload.
  }
  listeners.forEach((listener) => listener());
}

/** The selected tenant, shared by every page and remembered in this browser. */
export function useDevTenant(): [string, (id: string) => void] {
  const tenantId = useSyncExternalStore(subscribe, readTenant, () => DEV_TENANTS[0].id);
  return [tenantId, writeTenant];
}

/** `apiRequest` with the tenant header and a JSON body. */
export function tenantRequest<T>(
  tenantId: string,
  path: string,
  method: "GET" | "POST" | "PATCH" | "PUT" = "GET",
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

export function TenantSelect({
  value,
  onChange,
}: {
  value: string;
  onChange: (id: string) => void;
}) {
  return (
    <label className="filter-field">
      <Typography.Text type="secondary">Tenant</Typography.Text>
      <Select
        aria-label="Tenant"
        style={{ width: 220 }}
        value={value}
        onChange={onChange}
        options={DEV_TENANTS.map((t) => ({ value: t.id, label: t.name }))}
      />
    </label>
  );
}
