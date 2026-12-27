"use client";

import { formatPlate, normalizePlate } from "@/lib/plate";
import { App, Button, Dropdown, Input, Select, Table, Typography } from "antd";
import type { TableColumnsType } from "antd";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Chip, ListCard, SectionHeader, StatTile } from "@/components/ops";
import { useOpsCompany } from "@/components/ops-company";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { EndAllocationModal, VoidAllocationModal } from "./allocation-modals";
import { RegistrationModal } from "./registration-form";
import { type ParkedVehicle, type Zone, VEHICLE_TYPE_NAMES, formatDate, localToday, vehicleTypeName } from "./types";
import { ChangeVehicleModal } from "./vehicle-change";

type Action = "edit" | "change" | "end" | "void";
type TypeFilter = "all" | ParkedVehicle["vehicle_type"];
type CardFilter = "all" | "active" | "locked" | "none";

const CARD_FILTER_NAMES: Record<Exclude<CardFilter, "all">, string> = {
  active: "Card active",
  locked: "Card locked",
  none: "No card",
};

function cardState(v: ParkedVehicle): Exclude<CardFilter, "all"> {
  if (!v.card_code) return "none";
  return v.card_status === "locked" ? "locked" : "active";
}

/** Search by plate (spaces and dots ignored), owner, company, card code, space or make. */
function matches(v: ParkedVehicle, needle: string) {
  const text = needle.trim().toLowerCase();
  if (!text) return true;
  const plate = normalizePlate(needle);
  return (
    v.member_name.toLowerCase().includes(text) ||
    v.company_name.toLowerCase().includes(text) ||
    (v.card_code ?? "").toLowerCase().includes(text) ||
    v.space_number.toLowerCase().includes(text) ||
    (v.brand_model ?? "").toLowerCase().includes(text) ||
    (plate !== "" && normalizePlate(v.plate).includes(plate))
  );
}

function note(row: ParkedVehicle) {
  const parts = [`Space ${row.space_number}`];
  if (!row.card_code) parts.push("no card issued");
  else if (row.card_status === "locked") parts.push("card locked");
  return parts.join(", ");
}

function buildColumns(onAction: (action: Action, row: ParkedVehicle) => void) {
  const columns: TableColumnsType<ParkedVehicle> = [
    { title: "No.", key: "index", width: 56, align: "center", render: (_, __, i) => i + 1 },
    {
      title: "Company",
      dataIndex: "company_name",
      width: 170,
      render: (name: string) => <strong style={{ fontWeight: 600 }}>{name}</strong>,
    },
    {
      title: "Card code",
      dataIndex: "card_code",
      width: 110,
      align: "center",
      render: (code: string | null) => code ?? "",
    },
    { title: "Owner", dataIndex: "member_name", width: 170 },
    { title: "Plate", dataIndex: "plate", width: 130, render: (plate: string) => formatPlate(plate) },
    {
      title: "Make and model",
      dataIndex: "brand_model",
      width: 150,
      render: (value: string | null) => value ?? "",
    },
    {
      title: "Vehicle",
      dataIndex: "vehicle_type",
      width: 100,
      align: "center",
      render: (type: ParkedVehicle["vehicle_type"], row) => vehicleTypeName(type, row.plate),
    },
    {
      title: "Start date",
      dataIndex: "start_date",
      width: 115,
      align: "center",
      render: formatDate,
    },
    {
      title: "End date",
      dataIndex: "end_date",
      width: 115,
      align: "center",
      render: (value: string | null) => (value ? formatDate(value) : ""),
    },
    {
      title: "Status",
      key: "status",
      width: 150,
      render: (_, row) =>
        !row.card_code ? (
          <Chip tone="warn">No card</Chip>
        ) : row.card_status === "locked" ? (
          <Chip tone="inactive">Card locked</Chip>
        ) : (
          <Chip tone="active">Card active</Chip>
        ),
    },
    { title: "Note", key: "note", width: 190, render: (_, row) => note(row) },
    {
      title: "Actions",
      key: "actions",
      width: 110,
      fixed: "right",
      align: "center",
      render: (_, row) => (
        <Dropdown
          trigger={["click"]}
          menu={{
            items: [
              { key: "edit", label: "Edit registration" },
              { key: "change", label: "Change vehicle", disabled: row.card_status === "locked" },
              { key: "end", label: "End", disabled: row.card_status === "locked" },
              { type: "divider" },
              { key: "void", label: "Void (approved by mistake)", danger: true },
            ],
            onClick: ({ key }) => onAction(key as Action, row),
          }}
        >
          <Button size="small" aria-label={`Actions for ${row.plate}`}>
            Actions ▾
          </Button>
        </Dropdown>
      ),
    },
  ];
  return columns;
}

export function ParkingVehiclesPage() {
  const { message } = App.useApp();
  const [tenantId] = useDevTenant();
  // A link from the Spaces tab opens one space: `?zone=` sets the Zone filter, `?q=` the
  // search box (the space number) and `?company=` the Company filter (who holds the space).
  // This page's own Company filter: the Ops Hub sidebar company does not change it.
  const params = useSearchParams();
  const link = params.toString();
  const { companies } = useOpsCompany();
  const [companyId, setCompanyId] = useState<string | null>(params.get("company"));
  const [zoneId, setZoneId] = useState<string | null>(params.get("zone"));
  const [search, setSearch] = useState(params.get("q") ?? "");
  const [shownLink, setShownLink] = useState(link);
  if (shownLink !== link) {
    setShownLink(link);
    if (params.get("company")) setCompanyId(params.get("company"));
    if (params.get("zone")) setZoneId(params.get("zone"));
    if (params.get("q")) setSearch(params.get("q") ?? "");
  }
  const router = useRouter();
  const [typeFilter, setTypeFilter] = useState<TypeFilter>("all");
  const [cardFilter, setCardFilter] = useState<CardFilter>("all");
  // Every zone, for the Zone filter.
  const [zones, setZones] = useState<Zone[]>([]);
  const [onDate, setOnDate] = useState(localToday);
  const [toDate, setToDate] = useState("");
  const [vehicles, setVehicles] = useState<ParkedVehicle[]>([]);
  const [loading, setLoading] = useState(true);
  const [action, setAction] = useState<{ kind: Action; row: ParkedVehicle } | null>(null);
  const [adding, setAdding] = useState(false);

  const fetchData = useCallback(() => {
    const period = new URLSearchParams({ on_date: onDate });
    if (toDate) period.set("to_date", toDate);
    const query = new URLSearchParams(period);
    query.set("limit", "500");
    if (companyId) query.set("company_id", companyId);
    return tenantRequest<ParkedVehicle[]>(tenantId, `/v1/parking/vehicles?${query}`)
      .then(setVehicles)
      .catch(() => message.error("Could not load the vehicle list."))
      .finally(() => setLoading(false));
  }, [tenantId, companyId, onDate, toDate, message]);

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  useEffect(() => {
    tenantRequest<Zone[]>(tenantId, "/v1/parking/zones")
      .then(setZones)
      .catch(() => setZones([]));
  }, [tenantId]);

  // Filter changes re-run the effect above; show the spinner until it finishes.
  function startLoading() {
    setLoading(true);
  }

  function reload() {
    startLoading();
    void fetchData();
  }

  function afterSave() {
    setAction(null);
    reload();
  }

  // Zone names are unique in a tenant, and each registration carries its zone's name.
  const zoneName = zones.find((z) => z.id === zoneId)?.name;
  const zoneRows = zoneId ? vehicles.filter((v) => v.zone_name === zoneName) : vehicles;
  const rows = zoneRows.filter(
    (v) =>
      matches(v, search) &&
      (typeFilter === "all" || v.vehicle_type === typeFilter) &&
      (cardFilter === "all" || cardState(v) === cardFilter),
  );
  const today = localToday();
  const filtered =
    onDate !== today ||
    toDate !== "" ||
    !!companyId ||
    !!zoneId ||
    typeFilter !== "all" ||
    cardFilter !== "all" ||
    search.trim() !== "";

  function clearFilters() {
    // Only dates and company are fetched again; the other filters narrow the rows already
    // loaded. Showing the spinner when nothing is fetched would leave it spinning.
    if (onDate !== today || toDate !== "" || companyId) startLoading();
    setOnDate(today);
    setToDate("");
    setSearch("");
    setTypeFilter("all");
    setCardFilter("all");
    setCompanyId(null);
    setZoneId(null);
    // Drop a link's query, so it does not look like it still applies.
    if (link) router.replace("/admin/registration");
  }
  const cars = rows.filter((v) => v.vehicle_type === "car").length;
  const scooters = rows.length - cars;
  const close = () => setAction(null);
  const rowFor = (kind: Action) => (action?.kind === kind ? action.row : null);

  return (
    <>
      <SectionHeader
        title="Parking registration"
        lead={
          <>
            Vehicles with a space in the selected date range. Leave &quot;To date&quot; empty to
            include spaces that start later. New spaces are approved from their request on{" "}
            <Link href="/requests">Service requests</Link>, or added here by hand.
          </>
        }
        addLabel="Add registration"
        onAdd={() => setAdding(true)}
      />

      <div className="filter-bar">
        <label className="filter-field">
          <Typography.Text type="secondary">From date</Typography.Text>
          <Input
            aria-label="From date"
            type="date"
            style={{ width: 150 }}
            value={onDate}
            max={toDate || undefined}
            onChange={(e) => {
              if (!e.target.value) return;
              startLoading();
              setOnDate(e.target.value);
            }}
          />
        </label>
        <label className="filter-field">
          <Typography.Text type="secondary">To date</Typography.Text>
          <Input
            aria-label="To date"
            type="date"
            style={{ width: 150 }}
            value={toDate}
            min={onDate}
            onChange={(e) => {
              startLoading();
              setToDate(e.target.value);
            }}
          />
        </label>
        <label className="filter-field">
          <Typography.Text type="secondary">Company</Typography.Text>
          <Select
            aria-label="Company"
            style={{ width: 190 }}
            showSearch={{ optionFilterProp: "label" }}
            value={companyId ?? ""}
            onChange={(value: string) => {
              startLoading();
              setCompanyId(value || null);
            }}
            options={[
              { value: "", label: "All companies" },
              ...companies.map((c) => ({ value: c.id, label: c.name })),
            ]}
          />
        </label>
        <label className="filter-field">
          <Typography.Text type="secondary">Zone</Typography.Text>
          <Select
            aria-label="Zone"
            style={{ width: 170 }}
            showSearch={{ optionFilterProp: "label" }}
            allowClear
            placeholder="All zones"
            value={zoneId ?? undefined}
            onChange={(value?: string) => setZoneId(value ?? null)}
            options={zones.map((z) => ({
              value: z.id,
              label: `${z.name} · ${VEHICLE_TYPE_NAMES[z.vehicle_type].toLowerCase()}`,
            }))}
            notFoundContent="No zone matches."
          />
        </label>
        <label className="filter-field">
          <Typography.Text type="secondary">Vehicle</Typography.Text>
          <Select
            aria-label="Vehicle type"
            style={{ width: 130 }}
            value={typeFilter}
            onChange={setTypeFilter}
            options={[
              { value: "all", label: "All vehicles" },
              { value: "car", label: VEHICLE_TYPE_NAMES.car },
              { value: "scooter", label: VEHICLE_TYPE_NAMES.scooter },
            ]}
          />
        </label>
        <label className="filter-field">
          <Typography.Text type="secondary">Card</Typography.Text>
          <Select
            aria-label="Card status"
            style={{ width: 130 }}
            value={cardFilter}
            onChange={setCardFilter}
            options={[
              { value: "all", label: "All cards" },
              ...(Object.keys(CARD_FILTER_NAMES) as Exclude<CardFilter, "all">[]).map((k) => ({
                value: k,
                label: CARD_FILTER_NAMES[k],
              })),
            ]}
          />
        </label>
        <Button type="primary" onClick={reload}>
          Search
        </Button>
        <Button onClick={clearFilters} disabled={!filtered}>
          Clear
        </Button>
      </div>

      <div className="stat-tiles">
        <StatTile label="Total vehicles" value={rows.length} loading={loading} />
        <StatTile label="Cars" value={cars} loading={loading} />
        <StatTile label="Scooters" value={scooters} loading={loading} />
      </div>

      <ListCard
        title="Vehicles"
        toolbar={
          <Input.Search
            aria-label="Search registrations"
            style={{ width: 340 }}
            allowClear
            placeholder="Search plate, owner, company, card or space"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        }
      >
        <Table<ParkedVehicle>
          className="parking-sheet"
          rowKey="allocation_id"
          loading={loading}
          dataSource={rows}
          columns={buildColumns((kind, row) => setAction({ kind, row }))}
          pagination={{ pageSize: 50, hideOnSinglePage: true }}
          scroll={{ x: 1500 }}
          locale={{
            emptyText: search.trim()
              ? "No registration matches the search."
              : zoneId
                ? "No registration in this zone in the selected dates."
                : "No vehicles.",
          }}
          summary={() =>
            rows.length > 0 && (
              <Table.Summary.Row className="parking-sheet-total">
                <Table.Summary.Cell index={0} colSpan={6}>
                  Total
                </Table.Summary.Cell>
                <Table.Summary.Cell index={6} colSpan={6}>
                  {cars} {cars === 1 ? "car" : "cars"}, {scooters} {scooters === 1 ? "scooter" : "scooters"}
                </Table.Summary.Cell>
              </Table.Summary.Row>
            )
          }
        />
      </ListCard>

      <RegistrationModal
        key={action?.kind === "edit" ? action.row.allocation_id : adding ? "add" : "closed"}
        tenantId={tenantId}
        open={adding || action?.kind === "edit"}
        row={rowFor("edit")}
        onClose={() => {
          setAdding(false);
          close();
        }}
        onSaved={() => {
          setAdding(false);
          afterSave();
        }}
      />
      <ChangeVehicleModal
        tenantId={tenantId}
        row={rowFor("change")}
        onClose={close}
        onSaved={reload}
      />
      <EndAllocationModal
        tenantId={tenantId}
        row={rowFor("end")}
        onClose={close}
        onSaved={afterSave}
      />
      <VoidAllocationModal
        tenantId={tenantId}
        row={rowFor("void")}
        onClose={close}
        onSaved={afterSave}
      />
    </>
  );
}
