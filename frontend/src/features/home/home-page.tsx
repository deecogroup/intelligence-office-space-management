"use client";

import { Alert, Button } from "antd";
import Link from "next/link";
import { useState } from "react";
import { Panel, SectionHeader } from "@/components/ops";
import { apiRequest } from "@/lib/api";

const SECTIONS = [
  { href: "/parking/vehicles", title: "Parking registration", line: "Vehicles with a space, fees and card status." },
  { href: "/directory", title: "Directory", line: "Customer companies, members and their vehicles." },
  { href: "/users", title: "Users", line: "Staff accounts that can sign in." },
];

export function HomePage() {
  const [status, setStatus] = useState<"idle" | "loading" | "success" | "error">("idle");

  async function checkConnection() {
    setStatus("loading");
    try {
      const health = await apiRequest<{ status: string }>("/health");
      setStatus(health.status === "ok" ? "success" : "error");
    } catch {
      setStatus("error");
    }
  }

  return (
    <>
      <SectionHeader title="Welcome to DeeCo" lead="The shared workspace for the operations team." />
      <div className="stat-tiles">
        {SECTIONS.map((section) => (
          <Link key={section.href} href={section.href} className="stat-tile nav-tile">
            <span className="eyebrow">Open</span>
            <strong style={{ fontSize: 18 }}>{section.title}</strong>
            <span>{section.line}</span>
          </Link>
        ))}
      </div>
      <Panel title="Connection">
        <Button loading={status === "loading"} onClick={checkConnection}>
          Check connection
        </Button>
        {status === "success" && (
          <Alert style={{ marginTop: 12 }} type="success" showIcon title="Connected to the application server." />
        )}
        {status === "error" && (
          <Alert style={{ marginTop: 12 }} type="error" showIcon title="Could not connect. Please try again later." />
        )}
      </Panel>
    </>
  );
}
