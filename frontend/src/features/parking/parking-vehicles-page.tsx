"use client";

import { formatPlate } from "@/lib/plate";
import { App, Button, Dropdown, Input, Select, Table, Typography } from "antd";
import type { TableColumnsType } from "antd";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Chip, ListCard, SectionHeader, StatTile } from "@/components/ops";
import { TenantSelect, tenantRequest, useDevTenant } from "@/features/dev-tenant";
import {
  EditAllocationModal,
  EndAllocationModal,
  VoidAllocationModal,
} from "./allocation-modals";
import { type CompanyVehicles, type ParkedVehicle, formatDate, localToday } from "./types";
import { ChangeVehicleModal } from "./vehicle-change";

/** Fee columns stay empty until Billing (#33) provides `calculate_line`. */
const NOT_YET = "";

type Action = "edit" | "change" | "end" | "void";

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
      title: "Cars",
      key: "car",
      width: 80,
      align: "center",
      render: (_, row) => (row.vehicle_type === "car" ? 1 : ""),
    },
    {
      title: "Scooters",
      key: "scooter",
      width: 90,
      align: "center",
      render: (_, row) => (row.vehicle_type === "scooter" ? 1 : ""),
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
      title: "Fee",
      children: [
        { title: "1 month", key: "fee_month", width: 85, align: "center", render: () => NOT_YET },
        { title: "Half month", key: "fee_half", width: 85, align: "center", render: () => NOT_YET },
      ],
    },
    { title: "Amount", key: "amount", width: 100, align: "right", render: () => NOT_YET },
    { title: "Tax (10%)", key: "tax", width: 95, align: "right", render: () => NOT_YET },
    { title: "Total", key: "total", width: 100, align: "right", render: () => NOT_YET },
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
              { key: "edit", label: "Edit dates" },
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
  const [tenantId, setTenantId] = useDevTenant();
  const [companyId, setCompanyId] = useState<string | undefined>();
  const [onDate, setOnDate] = useState(localToday);
  const [toDate, setToDate] = useState("");
  const [vehicles, setVehicles] = useState<ParkedVehicle[]>([]);
  const [companies, setCompanies] = useState<CompanyVehicles[]>([]);
  const [loading, setLoading] = useState(true);
  const [action, setAction] = useState<{ kind: Action; row: ParkedVehicle } | null>(null);

  const fetchData = useCallback(() => {
    const period = new URLSearchParams({ on_date: onDate });
    if (toDate) period.set("to_date", toDate);
    const query = new URLSearchParams(period);
    query.set("limit", "500");
    if (companyId) query.set("company_id", companyId);
    return Promise.all([
      tenantRequest<ParkedVehicle[]>(tenantId, `/v1/parking/vehicles?${query}`),
      tenantRequest<CompanyVehicles[]>(tenantId, `/v1/parking/companies?${period}`),
    ])
      .then(([vehicleRows, companyRows]) => {
        setVehicles(vehicleRows);
        setCompanies(companyRows);
      })
      .catch(() => message.error("Could not load the vehicle list."))
      .finally(() => setLoading(false));
  }, [tenantId, companyId, onDate, toDate, message]);

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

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

  const cars = vehicles.filter((v) => v.vehicle_type === "car").length;
  const scooters = vehicles.length - cars;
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
            <Link href="/requests">Service requests</Link>.
          </>
        }
      />

      <div className="filter-bar">
        <TenantSelect
          value={tenantId}
          onChange={(value) => {
            startLoading();
            setTenantId(value);
            setCompanyId(undefined);
          }}
        />
        <label className="filter-field">
          <Typography.Text type="secondary">Company</Typography.Text>
          <Select
            aria-label="Company"
            style={{ width: 220 }}
            allowClear
            placeholder="All companies"
            value={companyId}
            onChange={(value) => {
              startLoading();
              setCompanyId(value);
            }}
            options={companies.map((c) => ({
              value: c.company_id,
              label: `${c.company_name} (${c.vehicle_count} vehicles)`,
            }))}
          />
        </label>
        <label className="filter-field">
          <Typography.Text type="secondary">From date</Typography.Text>
          <Input
            aria-label="From date"
            type="date"
            style={{ width: 170 }}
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
            style={{ width: 170 }}
            value={toDate}
            min={onDate}
            onChange={(e) => {
              startLoading();
              setToDate(e.target.value);
            }}
          />
        </label>
        <Button onClick={reload}>Reload</Button>
      </div>

      <div className="stat-tiles">
        <StatTile label="Total vehicles" value={vehicles.length} loading={loading} />
        <StatTile label="Cars" value={cars} loading={loading} />
        <StatTile label="Scooters" value={scooters} loading={loading} />
      </div>

      <ListCard
        title="Vehicles"
        toolbar={
          <span className="ops-note">
            Fees, amounts and tax will appear once the Billing module (#33) is done.
          </span>
        }
      >
        <Table<ParkedVehicle>
          className="parking-sheet"
          rowKey="allocation_id"
          loading={loading}
          dataSource={vehicles}
          columns={buildColumns((kind, row) => setAction({ kind, row }))}
          pagination={{ pageSize: 50, hideOnSinglePage: true }}
          scroll={{ x: 2000 }}
          locale={{ emptyText: "No vehicles." }}
          summary={() =>
            vehicles.length > 0 && (
              <Table.Summary.Row className="parking-sheet-total">
                <Table.Summary.Cell index={0} colSpan={6}>
                  Total
                </Table.Summary.Cell>
                <Table.Summary.Cell index={6} align="center">
                  {cars}
                </Table.Summary.Cell>
                <Table.Summary.Cell index={7} align="center">
                  {scooters}
                </Table.Summary.Cell>
                <Table.Summary.Cell index={8} colSpan={11} />
              </Table.Summary.Row>
            )
          }
        />
      </ListCard>

      <EditAllocationModal
        tenantId={tenantId}
        row={rowFor("edit")}
        onClose={close}
        onSaved={afterSave}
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
