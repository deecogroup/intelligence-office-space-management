"use client";

import { type ReactNode, createContext, useCallback, useContext, useEffect, useState } from "react";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";

/**
 * Ops Hub's customer company picker (UI/UX template, Ops Hub > Customers): the company chosen
 * in the sidebar scopes Members, Vehicles and Payment notices. Parking spaces and Parking
 * cards sit under Operation, for all companies; Registration has its own Company filter.
 * The Ops Hub layout holds it, so it stays while staff move between those pages; the tab
 * also keeps it across a reload.
 */

export type OpsCompany = { id: string; name: string };

type Value = {
  /** The chosen company, or null for all companies. */
  company: OpsCompany | null;
  companies: OpsCompany[];
  setCompanyId: (id: string | null) => void;
};

const KEY = "ops-company";
const OpsCompanyContext = createContext<Value>({
  company: null,
  companies: [],
  setCompanyId: () => {},
});

export function OpsCompanyProvider({ children }: { children: ReactNode }) {
  const [tenantId] = useDevTenant();
  const [companies, setCompanies] = useState<OpsCompany[]>([]);
  const [companyId, setId] = useState<string | null>(() => {
    try {
      return sessionStorage.getItem(KEY);
    } catch {
      return null; // No storage (private window, or the static build).
    }
  });

  useEffect(() => {
    tenantRequest<OpsCompany[]>(tenantId, "/v1/directory/companies")
      .then((rows) => setCompanies(rows.map(({ id, name }) => ({ id, name }))))
      .catch(() => setCompanies([]));
  }, [tenantId]);

  const setCompanyId = useCallback((id: string | null) => {
    setId(id);
    try {
      if (id) sessionStorage.setItem(KEY, id);
      else sessionStorage.removeItem(KEY);
    } catch {
      // Not kept; the choice still applies for now.
    }
  }, []);

  // A company of another tenant (or one no longer listed) counts as none.
  const company = companies.find((c) => c.id === companyId) ?? null;
  return (
    <OpsCompanyContext.Provider value={{ company, companies, setCompanyId }}>
      {children}
    </OpsCompanyContext.Provider>
  );
}

export function useOpsCompany() {
  return useContext(OpsCompanyContext);
}
