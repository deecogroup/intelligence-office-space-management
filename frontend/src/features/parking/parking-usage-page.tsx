"use client";

import { App, Input, Table } from "antd";
import type { TableColumnsType } from "antd";
import Link from "next/link";
import { useEffect, useState } from "react";
import { SectionHeader } from "@/components/ops";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { formatPlate, normalizePlate } from "@/lib/plate";
import { CardStatusChip } from "./parking-cards-page";
import { type CardStatus, type ParkedVehicle, type UsageDay, VEHICLE_TYPE_NAMES, cardHref, localToday, vehicleTypeName } from "./types";

/**
 * Parking usage (US-21 #62), Admin > Parking. Layout of the "Parking usage" board of the
 * Operations App in ui-ux-template.html, read only and with v1 data: every registration is
 * monthly, so there are no day bookings, times or "New booking". Day buttons, spaces in use
 * per vehicle type and the waitlist, then who holds a space on the chosen day.
 */

const DAYS_SHOWN = 5;

function addDays(iso: string, days: number) {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d + days)).toISOString().slice(0, 10);
}

function dayLabel(iso: string, today: string) {
  const [y, m, d] = iso.split("-").map(Number);
  const label = new Date(Date.UTC(y, m - 1, d)).toLocaleDateString("en-GB", {
    weekday: "short",
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  });
  return iso === today ? `Today, ${label}` : label;
}

function matches(v: ParkedVehicle, needle: string) {
  if (!needle) return true;
  const text = needle.toLowerCase();
  const plate = normalizePlate(needle);
  return (
    v.member_name.toLowerCase().includes(text) ||
    v.company_name.toLowerCase().includes(text) ||
    (plate !== "" && normalizePlate(v.plate).includes(plate))
  );
}

const COLUMNS: TableColumnsType<ParkedVehicle> = [
  { title: "Plate", dataIndex: "plate", width: 140, render: (plate: string) => formatPlate(plate) },
  { title: "Type", dataIndex: "vehicle_type", width: 90, render: (t: ParkedVehicle["vehicle_type"], v) => vehicleTypeName(t, v.plate) },
  { title: "Member", dataIndex: "member_name" },
  { title: "Company", dataIndex: "company_name" },
  { title: "Space", dataIndex: "space_number", width: 90 },
  {
    title: "Card",
    key: "card",
    width: 150,
    render: (_, v) =>
      v.card_code && v.card_status ? (
        <span className="spaces-card">
          <Link href={cardHref(v.card_code)} title="Open on Parking cards">
            {v.card_code}
          </Link>
          <CardStatusChip status={v.card_status as CardStatus} />
        </span>
      ) : (
        <span className="ops-note">—</span>
      ),
  },
];

export function ParkingUsagePage() {
  const { message } = App.useApp();
  const [tenantId] = useDevTenant();
  const today = localToday();
  const [day, setDay] = useState(today);
  const [usage, setUsage] = useState<UsageDay | null>(null);
  const [search, setSearch] = useState("");

  useEffect(() => {
    let current = true;
    tenantRequest<UsageDay>(tenantId, `/v1/parking/usage?on_date=${day}`)
      .then((u) => current && setUsage(u))
      .catch(() => current && message.error("Could not load the parking usage."));
    return () => {
      current = false;
    };
  }, [tenantId, day, message]);

  const shown = usage && usage.on_date === day ? usage : null;
  const rows = (shown?.vehicles ?? []).filter((v) => matches(v, search.trim()));
  const days = Array.from({ length: DAYS_SHOWN }, (_, i) => addDays(today, i));
  const waiting = shown?.types.reduce((sum, t) => sum + t.waiting, 0) ?? 0;

  return (
    <>
      <SectionHeader title="Parking usage" lead="Who holds a space on each day. Registrations are monthly; this page only reads them." />

      <div className="usage-days" role="group" aria-label="Day">
        {days.map((d) => (
          <button key={d} type="button" className="usage-day" aria-pressed={d === day} onClick={() => setDay(d)}>
            {dayLabel(d, today)}
          </button>
        ))}
        <label className="usage-day-pick">
          <span className="ops-note">Other day</span>
          <Input
            type="date"
            aria-label="Other day"
            value={days.includes(day) ? "" : day}
            onChange={(e) => e.target.value && setDay(e.target.value)}
          />
        </label>
      </div>

      <div className="usage-tiles">
        {(shown?.types ?? []).map((t) => (
          <div key={t.vehicle_type} className="usage-tile">
            <span>{VEHICLE_TYPE_NAMES[t.vehicle_type]} spaces in use</span>
            <p>
              <strong>{t.in_use}</strong> of {t.capacity}
            </p>
            <div className="usage-bar" aria-hidden>
              <div style={{ width: `${t.capacity ? Math.min(100, (t.in_use / t.capacity) * 100) : 0}%` }} />
            </div>
            <span className="ops-note">
              {t.capacity - t.in_use > 0 ? `${t.capacity - t.in_use} not held on this day` : "All held on this day"}
            </span>
          </div>
        ))}
        {shown && (
          <div className="usage-tile">
            <span>Waitlist</span>
            <p>
              <strong>{waiting}</strong> waiting
            </p>
            <div className="usage-bar" aria-hidden />
            <span className="ops-note">
              {waiting ? (
                <>
                  {shown.types
                    .filter((t) => t.waiting)
                    .map((t) => `${t.waiting} ${t.vehicle_type === "car" ? "car" : "scooter"}${t.waiting === 1 ? "" : "s"}`)
                    .join(", ")}{" "}
                  waiting now
                </>
              ) : (
                "Nobody waiting now"
              )}
            </span>
          </div>
        )}
      </div>

      <div className="list-card">
        <div className="list-card-head">
          <span>Registrations on the selected day</span>
          <Input.Search
            aria-label="Search by plate, name or company"
            style={{ width: 300 }}
            allowClear
            placeholder="Search by plate, name or company"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <Table<ParkedVehicle>
          rowKey="allocation_id"
          loading={!shown}
          dataSource={rows}
          columns={COLUMNS}
          pagination={{ pageSize: 50, hideOnSinglePage: true }}
          scroll={{ x: 760 }}
          locale={{ emptyText: search.trim() ? "No registration matches." : "Nobody holds a space on this day." }}
        />
      </div>
    </>
  );
}
