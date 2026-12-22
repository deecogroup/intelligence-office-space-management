"use client";

import { App, Input, Select, Table } from "antd";
import type { TableColumnsType } from "antd";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { SectionHeader } from "@/components/ops";
import { ImportButton } from "@/features/imports/import-links";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { formatPlate } from "@/lib/plate";
import { CardStatusChip } from "./parking-cards-page";
import {
  type ParkingSpace,
  type Zone,
  VEHICLE_TYPE_NAMES,
  cardHref,
  formatDate,
  formatDay,
  spaceRegistrationHref,
} from "./types";

/**
 * Parking spaces (US-21 #62), Admin > Parking. Layout of the "Parking spaces" board of the
 * Operations App in ui-ux-template.html, with v1 data: the spaces with today's holder and
 * card, narrowed by a searchable zone picker. Read only (DC-98): code makes, numbers
 * (`B1-001`) and removes the spaces from each zone's number of places on the Zones tab. The
 * list shows the spaces held, booked from a later day or offered to the waitlist; free and
 * blocked places are counted in the summary bar, not listed. Card actions stay on the
 * Parking cards page; the card links there.
 */

function zoneLine(zone: Zone) {
  const parts = [`${zone.held_count} held`, `${zone.free_count} free`];
  if (zone.booked_count) parts.push(`${zone.booked_count} booked`);
  if (zone.offered_count) parts.push(`${zone.offered_count} for waitlist`);
  if (zone.disabled_count) parts.push(`${zone.disabled_count} blocked`);
  return `Zone ${zone.name}: ${parts.join(", ")}`;
}

function HolderCell({ space }: { space: ParkingSpace }) {
  if (space.holder) {
    return (
      <Link href={spaceRegistrationHref(space, space.holder?.company_id)} title="Open this registration on Registration">
        {space.holder.company_name} · {formatPlate(space.holder.plate)}
        <div className="ops-note">{space.holder.member_name}</div>
      </Link>
    );
  }
  if (space.booked_from) {
    return (
      <Link href={spaceRegistrationHref(space, space.booked?.company_id)} title="Open this registration on Registration">
        Booked from {formatDate(space.booked_from)}
        {space.booked && (
          <div className="ops-note">
            {space.booked.company_name} · {formatPlate(space.booked.plate)}
          </div>
        )}
      </Link>
    );
  }
  if (space.hold) {
    // US-24, DC-41 (one reply): a hold for a service request is confirmed by code at once and
    // waits for staff to approve; it does not end by itself.
    if (space.hold.request_id && space.hold.status === "confirmed") {
      return <>Held for a request · waiting for staff approval</>;
    }
    return space.hold.status === "confirmed" ? (
      <>Held for the waitlist · accepted, waiting for approval</>
    ) : (
      <>Held for the waitlist until {formatDay(space.hold.expires_at)}</>
    );
  }
  if (space.status === "disabled") return <span className="ops-note">{space.disabled_reason}</span>;
  return <span className="ops-note">Free</span>;
}

function CardCell({ space }: { space: ParkingSpace }) {
  // Before a booked registration starts, its card is already issued on approval.
  const registration = space.holder ?? space.booked;
  const code = registration?.card_code;
  const status = registration?.card_status;
  if (!code || !status) return <span className="ops-note">No card</span>;
  return (
    <span className="spaces-card">
      <Link href={cardHref(code)} title="Open on Parking cards">
        {code}
      </Link>
      <CardStatusChip status={status} />
    </span>
  );
}

export function ParkingSpacesPage() {
  const { message } = App.useApp();
  const [tenantId] = useDevTenant();
  const [zones, setZones] = useState<Zone[] | null>(null);
  // `?zone=<id>` (links from the Zones tab) opens the spaces of that zone.
  const linkedZone = useSearchParams().get("zone");
  const [zoneId, setZoneId] = useState<string | null>(linkedZone);
  // Following another zone link (or the plain Spaces tab) while the page is open.
  const [shownLink, setShownLink] = useState(linkedZone);
  if (shownLink !== linkedZone) {
    setShownLink(linkedZone);
    setZoneId(linkedZone);
  }
  const [spaces, setSpaces] = useState<ParkingSpace[]>([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const fetchData = useCallback(() => {
    // Always every space: the Ops Hub company picker does not filter this list.
    return Promise.all([
      tenantRequest<Zone[]>(tenantId, "/v1/parking/zones"),
      tenantRequest<ParkingSpace[]>(tenantId, "/v1/parking/spaces"),
    ])
      .then(([zoneRows, spaceRows]) => {
        setZones(zoneRows);
        setSpaces(spaceRows);
        setZoneId((current) =>
          current && zoneRows.some((z) => z.id === current) ? current : null,
        );
      })
      .catch(() => message.error("Could not load the parking spaces."))
      .finally(() => setLoading(false));
  }, [tenantId, message]);

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  const zone = zones?.find((z) => z.id === zoneId) ?? null;
  const needle = search.trim().toLowerCase();
  const plateNeedle = needle.replace(/[\s.\-]/g, "");
  const matches = (h: ParkingSpace["holder"]) =>
    h !== null &&
    (h.company_name.toLowerCase().includes(needle) ||
      h.member_name.toLowerCase().includes(needle) ||
      (plateNeedle !== "" && h.plate.toLowerCase().replace(/[\s.\-]/g, "").includes(plateNeedle)));
  // Free and blocked places are counted in the summary bar, not listed.
  const inUse = spaces.filter(
    (s) => (!zoneId || s.zone_id === zoneId) && (s.holder !== null || s.booked_from !== null || s.hold !== null),
  );
  const rows = inUse.filter(
    (s) =>
      !needle ||
      s.number.toLowerCase().includes(needle) ||
      (s.legacy_number ?? "").toLowerCase().includes(needle) ||
      matches(s.holder) ||
      matches(s.booked),
  );
  const shownZones = zone ? [zone] : (zones ?? []);
  const places = shownZones.reduce((sum, z) => sum + z.places, 0);

  const columns: TableColumnsType<ParkingSpace> = [
    {
      title: "Space",
      dataIndex: "number",
      width: 120,
      // Opens its registration. The number from before DC-98 stays findable, shown small.
      render: (n: string, s) => (
        <>
          {s.holder || s.booked_from ? (
            <Link href={spaceRegistrationHref(s, s.holder?.company_id)} title="Open the registration of this space">
              <strong>{n}</strong>
            </Link>
          ) : (
            <strong>{n}</strong>
          )}
          {s.legacy_number && s.legacy_number !== n && <div className="ops-note">was {s.legacy_number}</div>}
        </>
      ),
    },
    { title: "Zone", dataIndex: "zone_name", width: 90 },
    { title: "Type", dataIndex: "vehicle_type", width: 90, render: (t: ParkingSpace["vehicle_type"]) => VEHICLE_TYPE_NAMES[t] },
    { title: "Holder", key: "holder", render: (_, s) => <HolderCell space={s} /> },
    { title: "Card", key: "card", width: 150, render: (_, s) => <CardCell space={s} /> },
  ];

  return (
    <>
      <SectionHeader
        title="Parking spaces"
        lead="Car and scooter spaces BeBee allocates by month. Code numbers each zone's spaces (B1-001); set a zone's places on the Zones tab."
        extra={<ImportButton kind="spaces" />}
      />

      <div className="list-card">
        <div className="list-card-head">
          <span>{zone ? `${VEHICLE_TYPE_NAMES[zone.vehicle_type]} spaces, zone ${zone.name}` : "Spaces in all zones"}</span>
          <Select
            aria-label="Search zone"
            style={{ width: 240, marginLeft: "auto" }}
            showSearch={{ optionFilterProp: "label" }}
            allowClear
            placeholder="All zones"
            value={zoneId ?? undefined}
            onChange={(value?: string) => {
              setZoneId(value ?? null);
              setSearch("");
            }}
            options={(zones ?? []).map((z) => ({
              value: z.id,
              label: `${z.name} · ${VEHICLE_TYPE_NAMES[z.vehicle_type]}${z.status === "inactive" ? " (closed)" : ""}`,
            }))}
            notFoundContent="No zone matches."
          />
          <Input.Search
            aria-label="Search by space, old number or holder"
            style={{ width: 300 }}
            allowClear
            placeholder="Search by space, old number or holder"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <div className="spaces-summary" aria-label="Summary">
          <span>
            Showing <strong>{rows.length}</strong> of {places} places
            <span className="spaces-summary-label"> (free and blocked places are not listed below)</span>
          </span>
          {zone ? (
            <span>{zoneLine(zone)}</span>
          ) : (
            shownZones.length > 0 && (
              <span className="spaces-summary-capacity">
                <span className="spaces-summary-label">Free places:</span>
                {shownZones.map((z) => (
                  <span key={z.id} className="spaces-summary-pill">
                    {z.name}: <strong>{z.free_count}</strong> of {z.places} free
                  </span>
                ))}
              </span>
            )
          )}
        </div>
        <Table<ParkingSpace>
          rowKey="id"
          loading={loading}
          dataSource={rows}
          columns={columns}
          pagination={{ pageSize: 50, hideOnSinglePage: true }}
          scroll={{ x: 640 }}
          locale={{
            emptyText: needle
              ? "No space matches."
              : zone
                ? "No space in this zone is held, booked or offered."
                : "No space is held, booked or offered.",
          }}
        />
      </div>
    </>
  );
}
